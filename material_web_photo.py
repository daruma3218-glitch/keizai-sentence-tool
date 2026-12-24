"""Manual reference photo for one Russian scene. No image generation or auto-adoption."""
import hashlib
import http.client
import ipaddress
import socket
import ssl
from io import BytesIO
from urllib.parse import quote, urljoin, urlsplit

from PIL import Image
from safe_images import open_image
import subscription_runtime
import web_searcher


class PhotoUnavailable(ValueError):
    pass


def _read(url, image=False):
    """Fetch public HTTPS only. Pin the validated address on each redirect, with TLS for the original host."""
    for _ in range(4):
        link = urlsplit(url)
        if (link.scheme != "https" or not link.hostname or link.username is not None or link.password is not None
                or link.port not in (None, 443) or "\\" in url or any(ch.isspace() for ch in url)
                or web_searcher._is_youtube_url(url)):
            raise ValueError("invalid source")
        host = link.hostname.encode("idna").decode("ascii")
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(a[4][0]) for a in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise ValueError("invalid source")
        ip = min(ips, key=lambda value: value.version)
        context = ssl.create_default_context()
        connection = http.client.HTTPSConnection(host, timeout=8, context=context)
        try:
            with socket.create_connection((str(ip), 443), timeout=8) as raw:
                connection.sock = context.wrap_socket(raw, server_hostname=host)
                path = quote(link.path or "/", safe="/%:;@!$&'()*+,=-._~")
                if link.query:
                    path += "?" + quote(link.query, safe="=&%/:?,;+@-._~")
                connection.request("GET", path, headers={"User-Agent": web_searcher._download_ua(url),
                                                          "Accept-Encoding": "identity"})
                with connection.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                        url = urljoin(url, response.getheader("Location"))
                        continue
                    kind = response.getheader("Content-Type", "").lower()
                    if response.status != 200 or not (kind.startswith("image/") if image else "html" in kind):
                        raise ValueError("unavailable source")
                    if not image:
                        return response.read(200_000)
                    data = response.read(8_000_001)
                    if len(data) > 8_000_000:
                        raise ValueError("image too large")
                    return data
        finally:
            connection.close()
    raise ValueError("too many redirects")


def _is_logo(picture):
    """ほとんどが同じ1色の絵（サイトのロゴや題字）。写真は、空や壁が広くても色が散る。"""
    picture.thumbnail((160, 160))
    picture = picture.convert("RGBA")
    flat = Image.new("RGB", picture.size, "white")
    flat.paste(picture, mask=picture.getchannel("A"))
    colors = flat.point(lambda value: value & 0xF8).getcolors(flat.width * flat.height)
    return max(count for count, _ in colors) > 0.7 * flat.width * flat.height


def find(row, output, candidates):
    sentence = str(row.get("sentence") or "").strip()
    if not sentence:
        raise PhotoUnavailable("この場面に検索元の原稿がありません。")
    if {"*", "sentence-web-search"}.intersection(subscription_runtime.api_switch_status()["tools"]):
        raise PhotoUnavailable("Web検索が従量課金の設定になっているため、検索を開始していません。")
    seen = {entry.get("sha256") for entry in candidates}
    result = {}

    def lookup(url):
        try:
            if url.startswith("https://") and "wikipedia.org/wiki/" in url:
                thumb = web_searcher._wikipedia_image_url(url)
            else:
                html = _read(url).decode("utf-8", errors="ignore")
                thumb = web_searcher._extract_og_image(html, base_url=url)
            if not thumb:
                return ""
            data = _read(thumb, image=True)
            if hashlib.sha256(data).hexdigest() in seen:
                return ""
            with open_image(BytesIO(data)) as photo:
                ext = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(photo.format)
                if not ext or min(photo.size) < 80 or photo.width * photo.height > 12_000_000 or getattr(photo, "is_animated", False):
                    return ""
                photo.verify()
            with open_image(BytesIO(data)) as photo:
                photo.load()
                if _is_logo(photo):
                    return ""
            result.update(data=data, ext=ext)
            return thumb
        except (OSError, ValueError, SyntaxError, http.client.HTTPException, Image.DecompressionBombError):
            return ""

    try:
        info = web_searcher.search_single_sentence(None, {
            "no": int(row["no"]), "query": sentence[:180], "topic": sentence[:32],
            "sentence": sentence, "material_type": "scene",
        }, profile="primary_media", image_lookup=lookup)
    except Exception as exc:
        raise PhotoUnavailable("Web写真の検索を完了できませんでした。候補と採用はそのままです。") from exc
    if not result or not info.get("thumb_url") or not info.get("source_url"):
        raise PhotoUnavailable("出典付きの新しいWeb写真が見つかりませんでした。元の候補と採用はそのままです。")
    path = output / ("web" + result["ext"])
    path.write_bytes(result["data"])
    return path, {"route": "web_photo", "origin": "web", "web_source_url": info["source_url"],
                  "web_source_title": info.get("source_title", ""), "web_source_type": info.get("source_type", ""),
                  "license": info.get("license", ""), "attribution": info.get("attribution", "")}
