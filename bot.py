import json, os, random, re, sys
from datetime import datetime, timezone
from urllib.parse import unquote

import requests

YT = "https://www.googleapis.com/youtube/v3/"
BSKY = "https://bsky.social/xrpc/"
STATE = "publicados.json"
MIN_MINUTES = int(os.getenv("MIN_MINUTES", "40"))  # 0 = sin filtro de duración


def yt(endpoint, **params):
    params["key"] = os.environ["YOUTUBE_API_KEY"]
    r = requests.get(YT + endpoint, params=params, timeout=30)
    if not r.ok:  # no se imprime la URL porque contiene la clave
        raise RuntimeError(f"Error de YouTube {r.status_code}: {r.json().get('error', {}).get('message')}")
    return r.json()


def playlist_of(url):
    url = unquote(url)  # p. ej. %C3%B3 -> ó
    if m := re.search(r"[?&]list=([\w-]+)", url):
        return m[1]
    if m := re.search(r"/channel/(UC[\w-]+)", url):
        query = {"id": m[1]}
    elif m := re.search(r"/(@[^/?#]+)", url):
        query = {"forHandle": m[1]}
    elif m := re.search(r"/user/([^/?#]+)", url):
        query = {"forUsername": m[1]}
    else:
        raise RuntimeError(f"Enlace no reconocido: {url}")
    items = yt("channels", part="contentDetails", **query).get("items")
    if not items:
        raise RuntimeError(f"Canal no encontrado: {url}")
    return items[0]["contentDetails"]["relatedPlaylists"]["uploads"]


def videos_in(playlist):
    token = None
    while True:
        data = yt("playlistItems", part="contentDetails", playlistId=playlist,
                  maxResults=50, **({"pageToken": token} if token else {}))
        for item in data["items"]:
            yield item["contentDetails"]["videoId"]
        token = data.get("nextPageToken")
        if not token:
            return


def details(video_id):
    """Devuelve el vídeo solo si es público y suficientemente largo."""
    items = yt("videos", part="snippet,status,contentDetails", id=video_id).get("items")
    if not items or items[0]["status"]["privacyStatus"] != "public":
        return None
    d = items[0]["contentDetails"].get("duration", "")
    n = {u: int(v) for v, u in re.findall(r"(\d+)([DHMS])", d)}
    minutes = n.get("D", 0) * 1440 + n.get("H", 0) * 60 + n.get("M", 0)
    return items[0]["snippet"] if minutes >= MIN_MINUTES else None


EMOJIS = ["🎥", "🎞️", "📽️", "🎬", "🎦", "🍿", "📺"]


def compose(video_id, snippet):
    """El post es el título del vídeo, tal cual lo da YouTube."""
    text = f"{random.choice(EMOJIS)} {snippet['title']}"
    return text, f"https://youtu.be/{video_id}"


def publish(video_id, snippet):
    text, url = compose(video_id, snippet)
    r = requests.post(BSKY + "com.atproto.server.createSession", timeout=30, json={
        "identifier": os.environ["BSKY_HANDLE"], "password": os.environ["BSKY_APP_PASSWORD"]})
    r.raise_for_status()
    session = r.json()
    auth = {"Authorization": "Bearer " + session["accessJwt"]}

    card = {"uri": url, "title": snippet["title"], "description": ""}
    try:  # la miniatura es opcional
        img = requests.get(snippet["thumbnails"]["medium"]["url"], timeout=30)
        img.raise_for_status()
        up = requests.post(BSKY + "com.atproto.repo.uploadBlob", data=img.content, timeout=30,
                           headers={**auth, "Content-Type": "image/jpeg"})
        up.raise_for_status()
        card["thumb"] = up.json()["blob"]
    except (requests.RequestException, KeyError) as e:
        print("Sin miniatura:", e)

    record = {"$type": "app.bsky.feed.post", "text": text,
              "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
              "embed": {"$type": "app.bsky.embed.external", "external": card}}
    r = requests.post(BSKY + "com.atproto.repo.createRecord", headers=auth, timeout=30, json={
        "repo": session["did"], "collection": "app.bsky.feed.post", "record": record})
    r.raise_for_status()
    print("Publicado:\n" + text)


def main():
    with open("fuentes.txt", encoding="utf-8") as f:
        sources = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    if not sources:
        sys.exit("Añade al menos un enlace en fuentes.txt")
    done = []
    if os.path.exists(STATE):
        with open(STATE) as f:
            done = json.load(f)

    # Se elige una fuente al azar y solo se consulta esa (ahorra cuota de la API).
    # Si falla o ya está agotada, se prueba con otra.
    for attempt in range(2):
        errors = 0
        random.shuffle(sources)
        for source in sources:
            try:
                pending = list(set(videos_in(playlist_of(source))) - set(done))
            except (RuntimeError, requests.RequestException) as e:
                # no se imprime el detalle de requests: su URL contiene la clave
                print(f"AVISO, fuente omitida: {source} ({type(e).__name__ if isinstance(e, requests.RequestException) else e})")
                errors += 1
                continue
            random.shuffle(pending)
            for video_id in pending:
                if snippet := details(video_id):
                    publish(video_id, snippet)
                    with open(STATE, "w") as f:
                        json.dump(done + [video_id], f, indent=0)
                    return
        if errors:  # con fuentes fallando no se borra el historial
            break
        done = []  # ya se publicaron todos: empieza otra vuelta
    sys.exit("No se ha podido publicar ningún vídeo (revisa los avisos)")


if __name__ == "__main__":
    main()
