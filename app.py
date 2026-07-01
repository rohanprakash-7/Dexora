# app.py - Nova assistant (full file, with improved news helpers)
import warnings
import logging
import os
import datetime
import threading
import time
import xml.etree.ElementTree as ET

from flask import Flask, request, jsonify, render_template
import speech_recognition as sr
import pyttsx3
import webbrowser
import requests
from openai import OpenAI
import musicLibrary
import pyautogui
from PIL import ImageGrab
from gtts import gTTS
import pygame

# ---- Quiet noisy libraries and warnings ----
logging.getLogger("comtypes").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.INFO)
warnings.filterwarnings("ignore", message=r".*pkg_resources is deprecated as an API.*")
logging.getLogger("pygame").setLevel(logging.INFO)

# Try to load .env if python-dotenv is installed (optional)
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

# Try to import langdetect; fall back to a simple heuristic if not installed
try:
    from langdetect import detect, LangDetectException
    _LANGDETECT_AVAILABLE = True
except Exception:
    detect = None
    LangDetectException = Exception
    _LANGDETECT_AVAILABLE = False

# ---- Configuration & Logging ----
logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger("nova")

# Read keys from environment (DO NOT hardcode keys here)
NEWSAPI_KEY = os.getenv("NEWSAPI_KEY")       # set this in your shell or .env
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY") # set this in your shell or .env

if not NEWSAPI_KEY:
    logger.warning("NEWSAPI_KEY is not set in environment. News will not work until it is set.")
if not OPENAI_API_KEY:
    logger.warning("OPENAI_API_KEY is not set in environment. AI features will not work until it is set.")

# ---- Flask app ----
app = Flask(__name__)

# ---- Misc initializations ----
recognizer = sr.Recognizer()
engine = pyttsx3.init()

# ---- Text-to-speech helper (non-blocking) ----
def speak(text):
    """
    Speak text in a background thread using gTTS + pygame.
    Non-blocking for the main thread.
    """
    def play_audio(txt):
        try:
            if not isinstance(txt, str):
                logger.error("speak() expected a string")
                return
            tmpfile = "temp_nova.mp3"
            tts = gTTS(txt)
            tts.save(tmpfile)
            try:
                if not pygame.mixer.get_init():
                    pygame.mixer.init()
                pygame.mixer.music.load(tmpfile)
                pygame.mixer.music.play()
                while pygame.mixer.music.get_busy():
                    pygame.time.Clock().tick(10)
                try:
                    pygame.mixer.music.unload()
                except Exception:
                    pass
            except Exception as e:
                logger.error(f"pygame playback error: {e}")
            finally:
                try:
                    if os.path.exists(tmpfile):
                        os.remove(tmpfile)
                except Exception:
                    pass
        except Exception as e:
            logger.error(f"Error in speak background thread: {e}")

    threading.Thread(target=play_audio, args=(text,), daemon=True).start()

# ---- AI helper ----
def ai_process(command):
    """
    Uses OpenAI client to get assistant response.
    Requires OPENAI_API_KEY in the environment.
    """
    if not OPENAI_API_KEY:
        logger.error("OPENAI_API_KEY not set; cannot call OpenAI.")
        return "AI key is not set. Please configure OPENAI_API_KEY in environment."

    try:
        client = OpenAI(api_key=OPENAI_API_KEY)
        completion = client.chat_completions.create(
            model="gpt-3.5-turbo",
            messages=[
                {"role": "system", "content": "You are a virtual assistant named Nova skilled in general tasks like Alexa and Google Cloud. Give short responses please"},
                {"role": "user", "content": command}
            ],
            temperature=0.4,
            max_tokens=300
        )
        content = completion.choices[0].message.content if hasattr(completion, "choices") and completion.choices else None
        return content or "Sorry, I couldn't generate a response."
    except Exception as e:
        logger.exception("Error calling OpenAI:")
        return f"Error contacting AI service: {e}"

# ---- Utility helpers ----
def get_current_time():
    return datetime.datetime.now().strftime("%I:%M:%S %p")

def get_current_date():
    now = datetime.datetime.now()
    return f"{now.day}/{now.month}/{now.year}"

def wishme():
    hour = datetime.datetime.now().hour
    greeting = "Good Night Sir, See You Tomorrow" if hour < 4 or hour >= 20 else (
        "Good Evening Sir!" if hour >= 16 else (
            "Good Afternoon Sir!" if hour >= 12 else "Good Morning Sir!!"
        )
    )
    speak("Welcome back sir!")
    speak(greeting)

# ---- News helpers (category + language-safe, with English filtering) ----

def _call_newsapi(url, params, timeout=6):
    try:
        r = requests.get(url, params=params, timeout=timeout)
    except requests.exceptions.RequestException as e:
        return {'error': f'Network error while contacting NewsAPI: {e}'}
    if r.status_code != 200:
        try:
            err = r.json().get('message', r.text)
        except Exception:
            err = r.text
        return {'error': f'NewsAPI returned status {r.status_code}: {err}'}
    try:
        return r.json()
    except ValueError:
        return {'error': 'Invalid JSON response from NewsAPI.'}

def _fetch_google_news_rss(country='US', page_size=5):
    """Google News RSS (English) fallback - country like 'US' or 'IN'."""
    try:
        rss_url = f"https://news.google.com/rss?hl=en-{country}&gl={country}&ceid={country}:en"
        r = requests.get(rss_url, timeout=6)
        if r.status_code != 200:
            return {'error': f'RSS fetch failed with status {r.status_code}'}
        root = ET.fromstring(r.content)
        items = root.findall('.//item') or []
        titles = []
        for item in items[:page_size]:
            title = item.findtext('title')
            if title:
                titles.append({'title': title, 'source': 'google_rss'})
        if titles:
            return {'articles': titles, 'totalResults': len(titles)}
        return {'error': 'RSS: No articles found.'}
    except Exception as e:
        return {'error': f'RSS fallback error: {e}'}

# simple topic keyword lists to help filter returned articles
_TOPIC_KEYWORDS = {
    'sports': ['football','cricket','soccer','tennis','basketball','fifa','olympic','formula','nba','mlb','nfl','goal','score','hat-trick','transfer','match','serie','la liga','premier league','rugby','boxing','boxing','golf'],
    'technology': ['tech','technology','software','apple','google','microsoft','intel','chip','ai','artificial intelligence','startup','phone','smartphone','galaxy','pixel','snapdragon','gpu'],
    'business': ['market','stock','shares','economy','business','earnings','revenue','dow','nasdaq','ftse','price target','investor','ipo'],
    # add more if needed
}

def _is_english(text):
    if not text or not text.strip():
        return False
    # prefer langdetect if available
    if _LANGDETECT_AVAILABLE and detect:
        try:
            lang = detect(text)
            return lang == 'en'
        except LangDetectException:
            return False
        except Exception:
            return False
    # lightweight heuristic fallback: check for common English words
    txt = text.lower()
    commons = [' the ', ' and ', ' is ', ' in ', ' for ', ' on ', ' with ', ' by ', ' at ']
    score = sum(1 for c in commons if c in f" {txt} ")
    return score >= 1  # at least one common word -> likely English

def _matches_topic(article, topic):
    # article may be dict with 'title' and possibly 'description'
    txt = (article.get('title') or '') + " " + (article.get('description') or '')
    txt = txt.lower()
    for kw in _TOPIC_KEYWORDS.get(topic, []):
        if kw in txt:
            return True
    return False

def get_news(api_key, country='in', page_size=5, category=None):
    """
    Category: 'sports','technology','business','general', etc. If provided,
    we prefer top-headlines with category. We filter results to English and
    by topic keywords when we requested a specific category.
    Returns: {'titles': [...]} or {'error': '...'}
    """
    if not api_key:
        return {'error': 'NewsAPI key not set. Please set NEWSAPI_KEY in your environment.'}

    base_top = 'https://newsapi.org/v2/top-headlines'
    base_every = 'https://newsapi.org/v2/everything'

    tries = []
    if category:
        # top-headlines accepts category + country
        tries.append((base_top, {'country': country, 'category': category, 'pageSize': page_size, 'apiKey': api_key}))
    # fallback tries
    tries.extend([
        (base_top, {'country': country, 'pageSize': page_size, 'apiKey': api_key}),
        (base_top, {'pageSize': page_size, 'apiKey': api_key}),
        # 'everything' supports language parameter — prefer English here
        (base_every, {'q': category or country, 'language': 'en', 'sortBy': 'publishedAt', 'pageSize': page_size, 'apiKey': api_key}),
    ])

    for url, params in tries:
        resp = _call_newsapi(url, params)
        if isinstance(resp, dict) and resp.get('error'):
            logger.debug(f"NewsAPI try failed ({url}): {resp.get('error')}")
            continue
        if resp.get('status') != 'ok':
            logger.debug(f"NewsAPI returned non-ok status for {url}: {resp}")
            continue
        articles = resp.get('articles', []) or []
        filtered = []
        for a in articles:
            title = a.get('title') or ''
            desc = a.get('description') or ''
            # ensure English: detect from title+description
            if not _is_english(title + " " + desc):
                continue
            # if user requested a specific category, prefer articles that match topic keywords
            if category:
                if not _matches_topic(a, category):
                    # skip if doesn't match requested topic
                    continue
            filtered.append(a)
            if len(filtered) >= page_size:
                break
        # if we got suitable headlines return them
        if filtered:
            titles = [f.get('title') for f in filtered][:page_size]
            return {'titles': titles}

    # final fallback: Google News RSS (English)
    rss = _fetch_google_news_rss(country=country.upper(), page_size=page_size*2)
    if rss.get('articles'):
        # rss returns list of dicts {title:..., source:...}
        filtered = []
        for item in rss['articles']:
            title = item.get('title') or ''
            if not _is_english(title):
                continue
            if category:
                # check keywords in title only for RSS fallback
                if not _matches_topic(item, category):
                    continue
            filtered.append(title)
            if len(filtered) >= page_size:
                break
        if filtered:
            return {'titles': filtered}

    return {'error': 'No news found by NewsAPI or RSS fallback. Try a different category or change country to "us".'}

# ---- Simple in-memory cache wrapper ----
_news_cache = {"key": (0, None)}

def cached_get_news(api_key, country='in', page_size=5, category=None, ttl=60):
    now = time.time()
    ts, data = _news_cache.get("key", (0, None))
    if data and (now - ts) < ttl and data.get('category') == category:
        logger.debug("Returning cached news")
        return data.get('payload')
    payload = get_news(api_key, country=country, page_size=page_size, category=category)
    _news_cache["key"] = (now, {'category': category, 'payload': payload})
    return payload

# ---- Flask routes ----
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/process_command', methods=['POST'])
def process_command():
    data = request.json
    command = data.get('command') if data else None
    if command:
        try:
            response = handle_command(command)
            return jsonify({'response': response})
        except Exception as e:
            logger.exception("Error handling command")
            return jsonify({'response': f'Error processing command: {e}'})
    return jsonify({'response': 'Invalid command'})

# ---- Main command handler ----
def handle_command(command):
    command = command.strip().lower()
    logger.debug(f"handle_command received: {command}")

    # Open websites
    if "open " in command:
        sites = {
            "google": "https://google.com",
            "gmail": "https://mail.google.com",
            "facebook": "https://facebook.com",
            "youtube": "https://youtube.com",
            "linkedin": "https://linkedin.com",
            "bit": "https://bitmangalore.edu.in/",
            "vardhaman": "https://vardhaman.org/",
            "instagram": "https://instagram.com",
            "snapchat": "https://snapchat.com",
        }
        for site_key, url in sites.items():
            if site_key in command:
                webbrowser.open(url)
                speak(f"Opening {site_key}")
                return f"Opening {site_key}"

    # Search (Google)
    if command.startswith("search "):
        query = command.split("search ", 1)[1]
        webbrowser.open(f"https://www.google.com/search?q={requests.utils.requote_uri(query)}")
        return f"Searching for {query} on Google"

    # YouTube search
    if command.startswith("youtube search "):
        query = command.split("youtube search ", 1)[1]
        webbrowser.open(f"https://www.youtube.com/results?search_query={requests.utils.requote_uri(query)}")
        return f"Searching for {query} on YouTube"

    # Close tab
    if "close" == command or command.startswith("close "):
        try:
            pyautogui.hotkey('ctrl', 'w')
            return "Tab closed"
        except Exception as e:
            logger.error(f"Error closing tab: {e}")
            return "Unable to close tab on this platform."

    # Screenshot
    if "screenshot" in command:
        try:
            screenshot = ImageGrab.grab()
            screenshot.save("screenshot.png")
            return "Screenshot taken and saved."
        except Exception as e:
            logger.error(f"Screenshot error: {e}")
            return f"Screenshot failed: {e}"

    # Time
    if "time" in command:
        current_time = get_current_time()
        speak(f"The current time is {current_time}")
        return f"The current time is {current_time}"

    # Date
    if "date" in command:
        current_date = get_current_date()
        speak(f"The current date is {current_date}")
        return f"The current date is {current_date}"

    # Identity
    if "who are you" in command:
        return "I'm Nova, a virtual assistant created by Nanditha Maram."

    if "how are you" in command:
        response = "I'm fine sir or ma'am. What about you?"
        speak(response)
        return response

    # Play music (from musicLibrary)
    if command.startswith("play "):
        song = command.split("play ", 1)[1].strip()
        song_url = musicLibrary.music.get(song)
        if not song_url:
            for k, v in musicLibrary.music.items():
                if song in k.lower():
                    song_url = v
                    break
        if song_url:
            webbrowser.open(song_url)
            return f"Playing {song}"
        return f"Song '{song}' not found in the library"

    # News (with optional category)
    if "news" in command:
        known = {"business","entertainment","general","health","science","sports","technology"}
        category = None
        for word in command.split():
            if word in known:
                category = word
                break

        # If you want more English results, change country='in' -> 'us'
        result = cached_get_news(NEWSAPI_KEY, country='in', page_size=5, category=category, ttl=60)
        if 'error' in result:
            speak(result['error'])
            return result['error']
        titles = result['titles']
        for i, t in enumerate(titles, start=1):
            short = t if len(t) < 140 else t[:137] + '...'
            speak(f"Headline {i}: {short}")
        return ' | '.join(titles)

    # Greetings
    if "hello" in command or command.strip() == "nova":
        return "Hello, I am Nova. How can I assist you today?"

    # Fallback to AI response
    output = ai_process(command)
    speak(output)
    return output

# ---- Run ----
if __name__ == "__main__":
    # On Windows, use_reloader=False avoids intermittent socket/reloader issues when using COM/audio libs
    app.run(host='0.0.0.0', port=5000, debug=True, use_reloader=False)
