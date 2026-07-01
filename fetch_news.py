# fetch_news.py — debug NewsAPI response
import requests, json

key = "f723a6d03f5a43c9aca1ac91c8a74c09"   # your key (do not paste this elsewhere)
url = "https://newsapi.org/v2/top-headlines"
params = {"country":"in", "pageSize":5, "apiKey":key}

r = requests.get(url, params=params, timeout=10)
print("Status code:", r.status_code)
try:
    payload = r.json()
except Exception as ex:
    print("Failed to parse JSON:", ex)
    print("Raw text:", r.text[:1000])
else:
    print(json.dumps(payload, indent=2))
