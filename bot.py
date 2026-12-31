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


def labelled(text, labels):
    m = re.search(rf"^[^\w\n]*(?:{labels})[ \t]*[:：][ \t]*(.+)$", text, re.I | re.M)
    return m[1].strip(" .-|") if m else None


EMOJIS = ["🎥", "🎞️", "📽️", "🎬", "🎦", "🍿", "📺"]
YEAR = r"(?:19|20)\d{2}"
NOISE = r"pel[ií]cula completa|full movie|cine cl[aá]sico"
TAGS = r"color|sub|hd\b|4k|restaur|remaster|español|castellano|latino|english|vose|full|movie|pel[ií]cula"
SPANISH = r"[ñ¿¡áéíóú]|\b(el|la|los|las|un|una|del|y)\b"
FOREIGN = r"\b(the|of|and|an|le|les|der|die|das|il|gli)\b"


def join_titles(a, b):
    """Si uno de los dos es claramente español y el otro no, devuelve 'Original (Español)'."""
    for original, spanish in ((a, b), (b, a)):
        if (re.search(SPANISH, spanish, re.I) and re.search(FOREIGN, original, re.I)
                and not re.search(SPANISH, original, re.I)
                and not re.search(TAGS, f"{a} {b}", re.I)):
            return f"{original} ({spanish})"
    return None


def clean(text):
    text = re.sub(rf"[\(\[][^\)\]]*(?:{NOISE}|{YEAR})[^\)\]]*[\)\]]", "", text, flags=re.I)
    text = re.sub(rf"(?:{NOISE}).*", "", text, flags=re.I)
    return text.strip(" .-–—:,\"«»")


def find_title(video_title, description):
    original = labelled(description, "t[ií]tulo original|original title")
    spanish = labelled(description, "t[ií]tulo en (?:español|españa|castellano)|t[ií]tulo|pel[ií]cula")
    if original and spanish and original.casefold() != spanish.casefold():
        return f"{original} ({spanish})"
    if original or spanish:
        return original or spanish

    parts = [p for p in map(clean, re.split(r"\||/| [-–—] ", video_title)) if p]
    if not parts:
        return None
    if m := re.fullmatch(r"(.+?) *\((.+)\)", parts[0]):  # "Original (Español)"
        if pair := join_titles(m[1], m[2]):
            return pair
    if len(parts) > 1 and (pair := join_titles(parts[0], parts[1])):  # "Original / Español"
        return pair
    if re.search(rf"{NOISE}|[\(\[] *{YEAR} *[\)\]]| [-–—|] *{YEAR}\b", video_title, re.I):
        return parts[0]
    return None


def bare_year(video_title):
    """Formato 'nombre 1951 reparto...': el año suelto va justo detrás del título."""
    m = re.match(r"(.{2,80}?)[ ,|–—-]+(189[5-9]|19\d\d|200\d|201[0-5])\b", video_title)
    if m and not re.search(rf"(?:{NOISE}) *$", m[1].strip(" -|,"), re.I):
        return clean(m[1]), m[2]
    return None, None


def capitalize(text):
    return text[0].upper() + text[1:] if text and text == text.lower() else text


def extract(video_title, description):
    """Solo devuelve datos escritos en el título o la descripción."""
    director = labelled(description, "director(?:a)?|direcci[oó]n|directed by|director/a")
    if not director:
        name = r"[A-ZÁÉÍÓÚÑ][\w'’.-]+(?: (?:(?:de|del|la|van|von|da|di) )*[A-ZÁÉÍÓÚÑ][\w'’.-]+){0,3}"
        m = re.search(rf"(?i:dirigid[ao] por|directed by|un (?:film|filme) de) +({name})",
                      f"{video_title}\n{description}")
        director = m[1].rstrip(".") if m else None
    if not director:  # "... dir roberto gavaldon" al final del título
        m = re.search(r"\bdir(?:\.|:| ) *([^\W\d_][^,|()\[\]\d/-]{3,40}?) *(?=$|[,|()\[\]/-])", video_title, re.I)
        director = m[1].title() if m and " " in m[1] else None

    m = (re.search(rf"[\(\[] *({YEAR}) *[\)\]]", video_title)
         or re.search(rf"(?:\||,| [-–—]) *({YEAR}) *(?=$|\||[-–—])", video_title))
    if m:
        year = m[1]
    else:
        value = labelled(description, "año|año de producci[oó]n|year|estreno")
        found = re.search(YEAR, value or "")
        year = found[0] if found else None

    title = find_title(video_title, description)
    short_title, short_year = bare_year(video_title)
    if short_year and year in (None, short_year):
        year = short_year
        title = title if title and not re.search(YEAR, title) else short_title
    return capitalize(title), director, year


def compose(video_id, snippet):
    title, _, year = extract(snippet["title"], snippet.get("description", ""))
    first = " - ".join(x for x in (title and title[:180], year) if x)
    text = first
    if text:
        text = f"{random.choice(EMOJIS)} {text}"
    return text, f"https://youtu.be/{video_id}"


def publish(video_id, snippet):
    text, url = compose(video_id, snippet)
    r = requests.post(BSKY + "com.atproto.server.createSession", timeout=30, json={
        "identifier": os.environ["BSKY_HANDLE"], "password": os.environ["BSKY_APP_PASSWORD"]})
    r.raise_for_status()
    session = r.json()
    auth = {"Authorization": "Bearer " + session["accessJwt"]}

    card = {"uri": url, "title": "YouTube", "description": ""}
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
