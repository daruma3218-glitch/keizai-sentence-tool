"""場面の出典を、動画内の表記と概要欄の2つの形で編集指示へ入れる（2026-12-22 さゆみさんの依頼・社長「合わせて」）。

流れ：原稿スタジオの本文・調査メモから段落ごとの出典 URL を読む（PC のワーカー・AI なし）
      → 資料の名前・著者・年・巻号などをそろえる → 研究や調査に触れる場面へ結び付ける → 人が選んで編集指示へ入れる

- 論文は DOI の公式データ（Crossref）か、ページに書かれた書誌情報をそのまま使う。AI は使わない
- それ以外は、ページの記載から PC のサブスク CLI が抜き出す。ページにも調査メモにも無い値は、コードで落として「要確認」にする
- 結果は案件の material_citations.json に置く。編集指示へは、人が選んだ時だけ書く
"""
from __future__ import annotations

import http.client
import html as html_module
import io
import ipaddress
import json
import logging
import re
import socket
import ssl
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

import material_store as store

FILE = "material_citations.json"
MODEL = "claude-opus-5-6"
KINDS = ("paper", "official", "international", "report", "news")
FIELDS = ("kind", "authors", "publisher", "year", "title", "container", "volume", "issue", "pages", "figure", "names")
# 出典の表記が要りそうな文。最後に選ぶのは人なので、少し広めに拾う
MENTION = re.compile(r"によると|によれば|研究|調査|論文|試算|統計|分析|白書|推計|報告|指数|アンケート|発表|公表|データ|説明して|解説して|まとめて")
MAX_SOURCES = 90
BATCH = 7

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="citations")
_LOCK = threading.Lock()
_ACTIVE = set()  # 準備中の案件
# PDF は1つずつ開く。1つ25MBまであり、6つ同時に開くとメモリーが約190MB増えて、画像づくりと重なると足りなくなる
_ONE_PDF = threading.Semaphore(1)


class CitationError(ValueError):
    pass


def running_count():
    with _LOCK:
        return len(_ACTIVE)


# ------------------------------------------------------------ 表記

def _year(value):
    match = re.search(r"(?:19|20)\d\d", str(value or ""))
    return match[0] if match else ""


def _people(authors):
    """動画内の表記。日本語の名前は「・」、海外の名前は姓だけ。3人以上は「ほか」。"""
    names = [str(a.get("family") or a.get("name") or "").strip() for a in authors]
    names = [n for n in names if n]
    if len(names) > 2:
        return names[0] + "ほか"
    return "・".join(names)


def _full_people(authors):
    names = []
    for a in authors:
        family, given = str(a.get("family") or "").strip(), str(a.get("given") or "").strip()
        name = str(a.get("name") or "").strip()
        if family and given:
            name = family + given if re.search(r"[ぁ-ゖ一-鿿]", family) else f"{given} {family}"
        names.append(name or family)
    names = [n for n in names if n]
    return "・".join(names[:6]) + ("ほか" if len(names) > 6 else "")


def _volume(item):
    volume, issue = str(item.get("volume") or "").strip(), str(item.get("issue") or "").strip()
    return (volume + "巻" if volume else "") + (issue + "号" if issue else "")


def _pages(value):
    pages = str(value or "").strip()
    if not pages:
        return ""
    if re.fullmatch(r"e?\d{5,}", pages):
        return "論文番号" + pages  # ページの代わりに論文ごとの番号を振る学術誌
    return pages if re.search(r"ページ|頁|p", pages) else pages + "ページ"


def render(item):
    """(動画内の表記, 概要欄の表記)。無い項目は詰める。"""
    year, title = str(item.get("year") or ""), str(item.get("title") or "").strip()
    # 題の中のかぎ括弧は、外側の「」と区別できるよう『』にする
    quoted = f"「{title.replace('「', '『').replace('」', '』').replace('｢', '『').replace('｣', '』')}」" if title else ""
    if item.get("kind") == "paper":
        inside = "、".join(v for v in (year, str(item.get("container") or "").strip()) if v)
        short = _people(item.get("authors") or []) + (f"（{inside}）" if inside else "")
        tail = "、".join(v for v in (str(item.get("container") or "").strip(), _volume(item), _pages(item.get("pages"))) if v)
        full = _full_people(item.get("authors") or []) + (f"（{year}）" if year else "") + quoted + tail
    else:
        name = str(item.get("publisher") or "").strip()
        short = name + (f"（{year}）" if year else "")
        full = short + quoted + "、".join(v for v in (str(item.get("figure") or "").strip(), _pages(item.get("pages"))) if v)
    return short, full


def missing(item):
    """人が確かめた方がよい点。"""
    paper = item.get("kind") == "paper"
    gaps = [label for label, ok in (
        ("著者" if paper else "発行機関", item.get("authors") if paper else item.get("publisher")),
        ("発表年", item.get("year")), ("論文名" if paper else "資料名", item.get("title"))) if not ok]
    if paper and not item.get("container"):
        gaps.append("掲載誌")
    return gaps


def block(item):
    """編集指示に入れる2行。"""
    one = lambda text: re.sub(r"\s+", " ", str(text)).strip()
    return f"出典：{one(item['caption'])}\n概要欄：{one(item['description'])}"


# ------------------------------------------------------------ 資料を読む

def public_ip(host, port):
    """つなぐ先の住所。社内・自分自身の住所なら止める（素材の Web 写真と同じ確かめ方）。"""
    ips = [ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise CitationError("読めない住所です")
    return str(min(ips, key=lambda value: value.version))


def fetch(url, limit=3_000_000):
    """公開の https／http だけを読む。つなぐ直前の住所が社内のものでないかを、転送のたびに確かめる。"""
    for _ in range(5):
        link = urlsplit(url)
        secure = link.scheme == "https"
        if (link.scheme not in ("https", "http") or not link.hostname or link.username is not None
                or link.port not in (None, 443 if secure else 80) or "\\" in url or any(ch.isspace() for ch in url)):
            raise CitationError("読めない住所です")
        host = link.hostname.encode("idna").decode("ascii")
        port = 443 if secure else 80
        ip = public_ip(host, port)
        connection = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(host, timeout=20)
        try:
            raw = socket.create_connection((ip, port), timeout=20)
            connection.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if secure else raw
            path = quote(link.path or "/", safe="/%:;@!$&'()*+,=-._~")
            if link.query:
                path += "?" + quote(link.query, safe="=&%/:?,;+@-._~")
            connection.request("GET", path, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0 Safari/537.36",
                "Accept-Language": "ja,en;q=0.8", "Accept-Encoding": "identity"})
            with connection.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                    url = urljoin(url, response.getheader("Location"))
                    continue
                if response.status != 200:
                    raise CitationError(f"ページを開けませんでした（{response.status}）")
                return response.getheader("Content-Type", "").lower(), response.read(limit)
        finally:
            connection.close()
    raise CitationError("転送が多すぎます")


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.title, self.text, self.skip, self.in_title = {}, "", [], 0, False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            key = (attrs.get("name") or attrs.get("property") or "").lower()
            if key and attrs.get("content"):
                self.meta.setdefault(key, []).append(attrs["content"].strip())
        elif tag == "title":
            self.in_title = True
        elif tag in ("script", "style", "nav", "noscript"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag in ("script", "style", "nav", "noscript") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip and data.strip():
            self.text.append(data.strip())


def _decode(data, kind):
    head = kind + " " + data[:3000].decode("ascii", "ignore")
    names = re.findall(r"charset=[\"']?([\w-]+)", head)
    for name in [*names, "utf-8", "cp932", "euc_jp"]:
        try:
            return data.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


def read_source(url):
    """{"meta", "text"}。書誌情報の欄と、見出しから先の本文の初めだけ。"""
    paper = re.match(r"(https://www\.jstage\.jst\.go\.jp/article/.+?)/_pdf", url)
    if paper:
        url = paper[1] + "/_article/-char/ja"  # PDF より書誌のページの方が正確
    kind, data = fetch(url)
    if data[:5] == b"%PDF-" or "pdf" in kind:
        import pypdf
        with _ONE_PDF:
            try:
                reader = pypdf.PdfReader(io.BytesIO(data if len(data) < 3_000_000 else fetch(url, 25_000_000)[1]))
                text = "\n".join((reader.pages[i].extract_text() or "") for i in range(min(3, len(reader.pages))))
                title = str((reader.metadata or {}).get("/Title") or "")
            except Exception as exc:  # 壊れた PDF・暗号化。資料の名前は調査メモから分かることがある
                logging.info("Could not read a source PDF: %s", type(exc).__name__)
                text = title = ""
            reader = None  # 次の PDF を開く前に手放す
        return {"meta": {"pdf_title": [title]} if title else {}, "text": re.sub(r"[ \t]+", " ", text)[:5000]}
    page = _Page()
    page.feed(_decode(data, kind))
    meta = dict(page.meta)
    if page.title.strip():
        meta["title"] = [html_module.unescape(page.title.strip())]
    return {"meta": meta, "text": re.sub(r"\s+", " ", " ".join(page.text))[:4000]}


# ------------------------------------------------------------ 書誌をそろえる

DOI = re.compile(r"10\.\d{4,9}/[^\s\"'<>?#&]+")


def find_doi(url, meta=None):
    for text in (*(meta or {}).get("citation_doi", []), *(meta or {}).get("dc.identifier", []), unquote(url)):
        match = DOI.search(text)
        if match:
            return re.sub(r"(?:/(?:full|pdf|abstract|epdf|meta))+$|\.pdf$|[.,;)]+$", "", match[0])
    return ""


def by_number(url):
    """住所に論文の番号がある所（NBER・ScienceDirect）は、ページを読まずに公式データを引ける。"""
    paper = re.search(r"nber\.org/.*?\bw(\d{4,5})\b", url)
    if paper:
        return crossref("10.3386/w" + paper[1], series=f"NBER Working Paper No. {paper[1]}")
    paper = re.search(r"sciencedirect\.com/science/article/(?:abs/)?pii/(S[0-9X]{16})", url)
    return crossref(None, search="alternative-id:" + paper[1]) if paper else None


def crossref(doi, series="", search=""):
    """DOI の公式データ。無い・論文でない時は None。"""
    try:
        if search:
            data = json.loads(fetch("https://api.crossref.org/works?rows=1&filter=" + search)[1])["message"]["items"][0]
        else:
            data = json.loads(fetch("https://api.crossref.org/works/" + quote(doi, safe="/"))[1])["message"]
    except (CitationError, OSError, ValueError, KeyError, IndexError, TypeError, http.client.HTTPException):
        return None
    issued = (data.get("published-print") or data.get("issued") or {}).get("date-parts") or [[None]]
    clean = lambda values: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html_module.unescape((values or [""])[0]))).strip()
    title = ": ".join(v for v in (clean(data.get("title")), clean(data.get("subtitle"))) if v)
    container = series or clean(data.get("container-title"))
    if not title or not container:
        return None
    return {"kind": "paper", "authors": [{k: a[k] for k in ("family", "given", "name") if a.get(k)} for a in data.get("author") or []],
            "year": str(issued[0][0] or ""), "title": title, "container": container, "volume": str(data.get("volume") or ""),
            "issue": str(data.get("issue") or ""), "pages": str(data.get("page") or ""), "via": "doi"}


def from_meta(meta):
    """論文のページが持つ書誌の欄（J-STAGE など）。"""
    one = lambda *keys: next((meta[k][0] for k in keys if meta.get(k)), "")
    title, container = one("citation_title"), one("citation_journal_title")
    if not title or not container:
        return None
    first, last = one("citation_firstpage"), one("citation_lastpage")
    authors = []
    for name in meta.get("citation_author", []) or meta.get("citation_authors", []):
        parts = [v.strip() for v in re.split(r",\s*", name, maxsplit=1)]
        if len(parts) == 2:
            authors.append({"family": parts[0], "given": parts[1]})
        else:
            parts = name.split()
            japanese = re.search(r"[぀-ヿ一-鿿]", name)
            authors.append({"family": parts[0] if japanese else parts[-1], "given": " ".join(parts[1:] if japanese else parts[:-1])}
                           if len(parts) > 1 else {"name": name})
    return {"kind": "paper", "authors": authors,
            "year": _year(one("citation_publication_date", "citation_date", "citation_year", "citation_online_date")),
            "title": title, "container": container, "volume": one("citation_volume"), "issue": one("citation_issue"),
            "pages": first + ("-" + last if last and last != first else ""), "via": "page"}


SYSTEM = ("あなたは動画の出典を整える編集者です。渡された資料の記載だけを使い、指示された形式の JSON だけを返します。"
          "記載に無いことは推測せず、空にします。ほかの操作はしません。")

_EXTRACT = """次の資料それぞれについて、出典の表記に使う項目を抜き出してください。

【項目】
- kind: "paper"（研究論文・ディスカッションペーパー・ワーキングペーパー）／"official"（国や自治体の統計・資料・法案・審議・白書）／
  "international"（OECD・IMF・世界銀行などの報告書やデータベース）／"report"（民間の研究所・企業・団体の資料）／"news"（報道）
- authors: 論文の著者だけ。[{{"family": "姓", "given": "名"}}]。海外の著者は資料のつづり（アルファベット）のまま。論文以外は []
- publisher: 発行した機関の名前。日本語の正式な名前（例: 国税庁、総務省統計局、大和総研、日本経済新聞、OECD）。省庁の一部局が出した資料は、資料に書かれた名前。
  海外の機関で、資料に日本語の名前が無い時は、資料のつづりのまま
- year: その資料が発表・公表された年（西暦4桁）。「令和8年」などは西暦に直す。分からなければ空
- title: 資料名・調査名・論文名・記事名。資料に書かれたとおり（サイト名や「｜国税庁」などの後ろは除く）。
  月ごとに更新される統計のページは、原稿が使っている月・年の名前にする
- container: 論文の掲載誌名か、シリーズ名（例: CESifo Working Paper No. 9149、RIETI Discussion Paper Series 21-J-022）。論文以外は空
- volume, issue, pages: 論文の巻・号・ページ。無ければ空
- figure: 原稿が使った図表の番号やページが、調査メモか資料に書かれている時だけ（例: 図表3、表13）。無ければ空
- names: 原稿の中でこの資料を呼んでいる言葉（例: ["大和総研"]、["ベルナルディーノ氏ら"]）。原稿に無ければ []

【資料】
{sources}

JSON の配列だけを返す。id は渡したものをそのまま使う:
[{{"id": "s1", "kind": "official", "authors": [], "publisher": "", "year": "", "title": "", "container": "", "volume": "", "issue": "", "pages": "", "figure": "", "names": []}}]"""

_LINK = """動画の原稿の各文について、その文が使っている資料を選んでください。画面に出典を表示するために使います。

【選び方】
- その文が、研究・調査・統計・試算・制度の内容などを資料にもとづいて述べている時だけ、その資料の id を書く。
- 1つの文に、直接の根拠になる資料だけ（ふつう1つ、多くて3つ）。同じ段落にあるだけの資料は選ばない。
- 「先ほどの試算」「この研究」のように前の文を受ける時も、その資料を選ぶ。
- 著者名や機関名は、カタカナと原語を対応させて判断する（ベルナルディーノ＝Bernardino）。
- 同じ研究の別の版（公開前の原稿と学術誌など）が並ぶ時は、原稿が年や版を示していればそれに合う方、無ければ学術誌に載った方を1つだけ選ぶ。
- 見出し、問いかけ、つなぎの文、資料と関係のない文、どの資料か決められない文は [] にする。

【資料】
{sources}

【文】（候補＝原稿スタジオで同じ段落に付いていた資料。候補に無い資料を選んでもよい）
{rows}

JSON の配列だけを返す: [{{"no": 12, "ids": ["s3"]}}]"""


# 公式サイトの住所から決まる発行機関。PDF の初めに名前が無い時に使う
OFFICES = {"nta.go.jp": "国税庁", "mof.go.jp": "財務省", "stat.go.jp": "総務省統計局", "soumu.go.jp": "総務省", "mhlw.go.jp": "厚生労働省",
           "meti.go.jp": "経済産業省", "maff.go.jp": "農林水産省", "mlit.go.jp": "国土交通省", "mext.go.jp": "文部科学省", "mofa.go.jp": "外務省",
           "cao.go.jp": "内閣府", "cas.go.jp": "内閣官房", "boj.or.jp": "日本銀行", "caa.go.jp": "消費者庁", "fsa.go.jp": "金融庁",
           "jftc.go.jp": "公正取引委員会", "shugiin.go.jp": "衆議院", "sangiin.go.jp": "参議院", "e-stat.go.jp": "総務省統計局",
           "oecd.org": "OECD", "imf.org": "IMF", "worldbank.org": "世界銀行", "wto.org": "WTO", "ilo.org": "ILO", "fao.org": "FAO",
           "impots.gouv.fr": "フランス公共財政総局", "bundesbank.de": "ドイツ連邦銀行", "ecb.europa.eu": "欧州中央銀行", "ec.europa.eu": "欧州委員会",
           "bls.gov": "米国労働統計局", "census.gov": "米国国勢調査局", "federalreserve.gov": "米連邦準備制度理事会"}


def office(url):
    host = (urlsplit(url).hostname or "").lower()
    return next((name for domain, name in OFFICES.items() if host == domain or host.endswith("." + domain)), "")


def _plain(text):
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", str(text)).casefold())


def _western_years(text):
    found = set(re.findall(r"(?:19|20)\d\d", unicodedata.normalize("NFKC", text)))
    for era, base in (("令和", 2018), ("平成", 1988), ("昭和", 1925)):
        for value in re.findall(era + r"\s*(\d+|元)\s*年?", unicodedata.normalize("NFKC", text)):
            found.add(str(base + (1 if value == "元" else int(value))))
    return found


def checked(item, evidence):
    """AI の答えのうち、資料か調査メモに書かれている値だけを残す。落とした項目の名前も返す。"""
    known, years = _plain(evidence), _western_years(evidence)
    result, dropped = {"kind": item.get("kind") if item.get("kind") in KINDS else "report", "authors": []}, []
    for author in item.get("authors") if isinstance(item.get("authors"), list) else []:
        if isinstance(author, dict) and _plain(author.get("family") or author.get("name")) and \
                _plain(author.get("family") or author.get("name")) in known:
            result["authors"].append({k: str(author[k])[:80] for k in ("family", "given", "name") if author.get(k)})
        else:
            dropped.append("著者")
    for key, label in (("publisher", "発行機関"), ("container", "掲載誌"), ("volume", "巻"), ("issue", "号"), ("pages", "ページ"), ("figure", "図表番号")):
        value = str(item.get(key) or "").strip()[:200]
        if value and _plain(value) not in known:
            # 掲載誌は「シリーズ名 No.」の並びが違うことがあるので、言葉の8割が資料にあればよい
            words = [w for w in re.findall(r"[A-Za-z]+|\d+|[぀-ヿ一-鿿]+", unicodedata.normalize("NFKC", value)) if len(w) > 1]
            if key not in ("container", "publisher") or not words or sum(_plain(w) in known for w in words) < len(words) * .8:
                dropped.append(label)
                value = ""
        result[key] = value
    year = _year(item.get("year"))
    if year and year not in years:
        dropped.append("発表年")
        year = ""
    result["year"] = year
    title = str(item.get("title") or "").strip()[:300]
    if re.fullmatch(r"[「『][^「」『』]*[」』]", title):
        title = title[1:-1]
    words = [w for w in re.findall(r"[A-Za-z]+|\d+|[ァ-ヿー]+|[一-鿿]+", unicodedata.normalize("NFKC", title)) if len(w) > 1 or w.isdigit()]
    if title and _plain(title) not in known and (not words or sum(_plain(w) in known for w in words) < len(words) * .8):
        dropped.append("資料名")
        title = ""
    result["title"] = title
    result["names"] = [str(n)[:40] for n in item.get("names") or [] if isinstance(n, str) and len(n) > 1][:5]
    return result, list(dict.fromkeys(dropped))


def _ask(prompt, tokens=8000):
    from utils import claude_query, parse_json_array
    answer = parse_json_array(claude_query(None, prompt, SYSTEM, max_tokens=tokens, model=MODEL, effort="medium", timeout_seconds=600))
    return [item for item in answer if isinstance(item, dict)] if isinstance(answer, list) else []


def describe(sources, ask=None, read=None):
    """[{id, url, memo, context}] → {id: 書誌と表記}。1件が読めなくても、ほかは続ける。"""
    ask, read = ask or _ask, read or read_source
    found, waiting = {}, []

    def official(source):
        """AI を使わずに決まるもの。決まらなければ、読めた記載を返す。"""
        doi = find_doi(source["url"])
        item = by_number(source["url"]) or (crossref(doi) if doi else None)
        if item:
            return item, None
        try:
            page = read(source["url"])
        except (CitationError, OSError, ValueError, http.client.HTTPException) as exc:
            logging.info("Could not read a citation source: %s", type(exc).__name__)
            return None, {"meta": {}, "text": ""}
        doi = find_doi("", page["meta"])
        return (crossref(doi) if doi else None) or from_meta(page["meta"]), page

    with ThreadPoolExecutor(max_workers=6) as pool:
        for source, (item, page) in zip(sources, pool.map(official, sources)):
            if item:
                found[source["id"]] = {**item, "dropped": []}
            else:
                waiting.append((source, page))

    def extract(batch):
        parts = []
        for source, page in batch:
            meta = {k: v[:3] for k, v in page["meta"].items() if re.search(
                r"title|site_name|author|publisher|date|time|description|citation", k)}
            parts.append(f"■ id: {source['id']}\nURL: {source['url']}\n調査メモ: {source.get('memo') or '（なし）'}\n"
                         f"原稿: {source.get('context') or '（なし）'}\nページの欄: {json.dumps(meta, ensure_ascii=False)[:1500]}\n"
                         f"資料の初めの部分: {page['text'][:3000] or '（読めませんでした。調査メモと URL から分かることだけ書く）'}")
        try:
            return {str(item.get("id")): item for item in ask(_EXTRACT.format(sources="\n\n".join(parts)))}
        except Exception as exc:
            logging.error("Could not describe citation sources: %s", type(exc).__name__)
            return {}

    batches = [waiting[i:i + BATCH] for i in range(0, len(waiting), BATCH)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for batch, answers in zip(batches, pool.map(extract, batches)):
            for source, page in batch:
                evidence = "\n".join([source["url"], office(source["url"]), source.get("memo") or "", source.get("context") or "", page["text"],
                                      *(v for values in page["meta"].values() for v in values)])
                item, dropped = checked(answers.get(source["id"], {}), evidence)
                if not item["publisher"] and item["kind"] != "paper":
                    item["publisher"] = office(source["url"])
                found[source["id"]] = {**item, "via": "ai" if page["text"] or page["meta"] else "memo", "dropped": dropped}
    result = {}
    for source in sources:
        item = found[source["id"]]
        caption, description = render(item)
        notes = [f"{label}が分かりません" for label in missing(item)]
        if item["via"] == "memo":
            notes.append("ページを読めなかったので、調査メモから作りました")
        result[source["id"]] = {**{k: item[k] for k in FIELDS if item.get(k)}, "url": source["url"], "via": item["via"],
                                "caption": caption, "description": description, "check": notes,
                                # そのまま入れてよい形か。足りない物は、人が書き足すまで自動では選ばない
                                "ready": not missing(item)}
    return result


# ------------------------------------------------------------ 場面へ結び付ける

def _pairs(text):
    text = _plain(text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def near(rows, paragraphs):
    """{場面の番号: 同じ段落に付いていた URL の一覧}。人が直した最終稿とは文が少し違うので、似た文で合わせる。"""
    lines = [(index, _pairs(part)) for index, p in enumerate(paragraphs)
             for part in re.split(r"(?<=[。？！?!])", p["text"]) if len(_plain(part)) >= 6]
    result, at = {}, 0
    for row in rows:
        mine, best, score = _pairs(row.get("sentence", "")), None, .5
        for index, other in lines if len(mine) >= 5 else ():
            same = 2 * len(mine & other) / max(1, len(mine) + len(other)) + (.03 if abs(index - at) <= 2 else 0)
            if same > score:
                best, score = index, same
        if best is None:
            continue
        at = best
        # 出典は根拠の段落の直後に置く決まり。1つ前の段落の根拠を、次の段落にまとめて付けていることもある
        urls = paragraphs[best]["urls"] or (paragraphs[best + 1]["urls"] if best + 1 < len(paragraphs) else [])
        if urls:
            result[str(row["no"])] = urls
    return result


def distinct(ids, sources):
    """同じ表記になる資料（同じ資料の別の URL）は1つにまとめる。"""
    seen, kept = set(), []
    for cid in ids:
        key = (sources[cid].get("caption"), sources[cid].get("description"))
        if cid not in kept and key not in seen:
            seen.add(key)
            kept.append(cid)
    return kept


def link(rows, sources, related, ask=None):
    """研究や調査に触れる文 → その文が使う資料。AI が答えられない時は {}（段落の対応だけを使う）。"""
    ask = ask or _ask
    targets = [i for i, row in enumerate(rows) if not str(row.get("sentence", "")).startswith("#")
               and (MENTION.search(row.get("sentence", "")) or str(row["no"]) in related)]
    if not targets or not sources:
        return {}
    names = "\n".join(f"{cid}: {s.get('caption')}「{s.get('title', '')}」{'／原稿での呼び方 ' + '・'.join(s['names']) if s.get('names') else ''}"
                      f"｜{(s.get('memo') or '')[:120]}" for cid, s in sources.items())
    result = {}
    parts = [targets[i:i + 70] for i in range(0, len(targets), 70)]

    def one(part):
        listed = "\n".join(f"№{rows[i]['no']}: {rows[i]['sentence']}\n  前の文: {rows[i - 1]['sentence'][:90] if i else ''}\n"
                           f"  候補: {', '.join(related.get(str(rows[i]['no']), [])[:8]) or 'なし'}" for i in part)
        try:
            return ask(_LINK.format(sources=names, rows=listed))
        except Exception as exc:
            logging.error("Could not link citations: %s", type(exc).__name__)
            return []

    allowed = {str(rows[i]["no"]) for i in targets}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for answers in pool.map(one, parts):
            for item in answers:
                no, ids = str(item.get("no")), item.get("ids")
                ids = [cid for cid in ids if cid in sources][:3] if isinstance(ids, list) else []
                if no in allowed and ids:
                    result[no] = distinct(ids, sources)
    return result


# 画面に出典を出すのに向いた文（同じ資料を使う文が続く時に、どの文へ入れるかの推奨）
STRONG = re.compile(r"によると|によれば|研究|調査|論文|試算|統計|分析|白書|発表|公表|推計|報告|会見|声明")
# 出演者自身の意見。資料をもとにしていても、出典を付けると資料の主張に見えるので、初めからは選ばない
OWN_VIEW = re.compile(r"個人的(?:な(?:見|考|意|感)|に)|見立てですが|私の(?:見立て|考え|意見|予想)|私見|私は.{0,30}(?:思|考え)")


def _named(row, ids, sources):
    """資料の名前や「研究」「調査」などが出てくる文か。画面に出典を出す文の目安（「〜によると」「〜の研究では」）。"""
    text = str(row.get("sentence", ""))
    if OWN_VIEW.search(text):
        return -1
    names = [n for cid in ids for n in (*(sources.get(cid, {}).get("names") or []), sources.get(cid, {}).get("publisher") or "") if len(n) > 1]
    return 2 if any(n in text for n in names) else 1 if STRONG.search(text) else 0


def plan(rows, suggested, sources):
    """同じ資料を使う文の続きを1つにまとめ、出典を入れる推奨の場面を1つ決める。

    文ごとに入れると、同じ出典が何度も画面に出てしまう。[{"nos": [...], "pick": no, "ids": [...],
    "named": 資料の名前や「研究」などが出てくるか}] を原稿の順で返す。"""
    groups, gap = [], 99
    for row in rows:
        ids = suggested.get(str(row["no"]))
        gap += 1
        if not ids:
            continue
        # 間に関係のない文が1つ挟まっても、同じ資料の話の続きとみる
        if groups and gap <= 2 and set(ids) & set(groups[-1]["ids"]):
            groups[-1]["rows"].append(row)
            groups[-1]["ids"] = list(dict.fromkeys(groups[-1]["ids"] + ids))
        else:
            groups.append({"rows": [row], "ids": list(ids)})
        gap = 0
    result = []
    for group in groups:
        score = lambda r: _named(r, suggested[str(r["no"])], sources)
        pick = max(group["rows"], key=score)  # 同じ点なら先の文
        result.append({"nos": [str(r["no"]) for r in group["rows"]], "pick": str(pick["no"]),
                       "ids": suggested[str(pick["no"])], "named": score(pick) > 0})
    return result


# ------------------------------------------------------------ 案件ごとの記録

def load(d):
    return store.read(Path(d) / FILE, None) or {"version": 1, "status": "none", "sources": {}, "suggested": {}, "related": {}}


def _save(d, change):
    with store.LOCK:
        state = load(d)
        change(state)
        state["updated_at"] = store.now()
        store.save(Path(d) / FILE, state)
        return state


def public(d):
    state = load(d)
    with _LOCK:
        working = Path(d).name in _ACTIVE
    if state["status"] == "running" and not working:
        state.update(status="failed", message="準備が途中で止まりました。もう一度「出典を読み込む」を押してください。")
    sources = {cid: {k: s[k] for k in ("url", "caption", "description", "check", "ready", "edited", "added") if k in s}
               for cid, s in state["sources"].items()}
    return {"status": state["status"], "message": state.get("message", ""), "project": state.get("project"), "working": working,
            "sources": sources, "suggested": state["suggested"], "related": state["related"],
            "plan": plan(store.source_rows(d), state["suggested"], state["sources"]) if state["suggested"] else [],
            "updated_at": state.get("updated_at", "")}


def prepare(d, request_sources):
    """原稿スタジオの出典を読み、書誌をそろえて場面へ結び付ける。人が直した表記と足した出典は残す。"""
    rows = store.source_rows(d)
    data = request_sources([r.get("sentence", "") for r in rows if len(r.get("sentence", "")) > 15])
    if not data.get("found"):
        return _save(d, lambda s: s.update(status="empty", message="原稿スタジオに、この回の案件が見つかりませんでした。資料の URL から出典を作れます。"))
    paragraphs, memo = data["paragraphs"], {m["url"]: m["line"] for m in data["memo"]}
    urls = list(dict.fromkeys(u for p in paragraphs for u in p["urls"]))[:MAX_SOURCES]
    project = {k: data.get(k, "") for k in ("title", "url")}
    if not urls:
        return _save(d, lambda s: s.update(status="empty", project=project,
                                           message="原稿スタジオのこの回には、出典の URL が登録されていません。資料の URL から出典を作れます。"))
    before = load(d)
    known = {s["url"]: (cid, s) for cid, s in before["sources"].items()}
    serial = max([int(cid[1:]) for cid in before["sources"]] or [0])
    ids, fresh = {}, []
    for url in urls:
        if url in known:
            ids[url] = known[url][0]
        else:
            serial += 1
            ids[url] = f"s{serial}"
        # 書誌がそろっている物は調べ直さない（やり直しは、足りない物だけ）
        if url not in known or (not known[url][1].get("edited") and known[url][1].get("check")):
            context = " ".join(p["text"] for p in paragraphs if url in p["urls"])[:900]
            fresh.append({"id": ids[url], "url": url, "memo": memo.get(url, ""), "context": context})
    described = describe(fresh)
    lines = {source["id"]: source["memo"] for source in fresh}

    def add_sources(state):
        for cid, item in described.items():
            if not state["sources"].get(cid, {}).get("edited"):
                state["sources"][cid] = {**item, "memo": lines[cid]}
        state.update(project=project, related={no: distinct([ids[u] for u in found if u in ids], state["sources"])
                                               for no, found in near(rows, paragraphs).items()})
    state = _save(d, add_sources)
    related = state["related"]
    suggested = link(rows, state["sources"], related)
    return _save(d, lambda s: s.update(status="ready", message="", suggested=suggested))


def start(d, request_sources, set_job=None):
    """裏で準備する。準備中なら何もしない。"""
    d = Path(d)
    with _LOCK:
        if d.name in _ACTIVE:
            return
        _ACTIVE.add(d.name)

    def work():
        try:
            if set_job:
                set_job()
            prepare(d, request_sources)
        except Exception as exc:
            message = str(exc) if isinstance(exc, ValueError) else "出典を読み込めませんでした。少し待って、もう一度お試しください。"
            logging.error("Could not prepare citations: %s", type(exc).__name__)
            try:
                _save(d, lambda s: s.update(status="ready" if s["sources"] and s["suggested"] else "failed", message=message))
            except OSError:
                logging.error("Could not save the citation status")
        finally:
            with _LOCK:
                _ACTIVE.discard(d.name)
    try:
        _save(d, lambda s: s.update(status="running", message=""))
        _POOL.submit(work)
    except Exception:  # 空きが無いなど。印を残すと、この回はずっと「読み込み中」に見え、更新も始まらない
        with _LOCK:
            _ACTIVE.discard(d.name)
        raise


def add_url(d, url, no):
    """原稿スタジオに無い資料を、URL か DOI から1件足す。"""
    url = str(url or "").strip()
    if re.fullmatch(r"(?:doi:\s*)?10\.\d{4,9}/\S+", url, re.I):
        url = "https://doi.org/" + re.sub(r"^doi:\s*", "", url, flags=re.I)
    if len(url) > 1000 or not re.fullmatch(r"https?://[^\s<>\"]+", url):
        raise CitationError("資料の URL か DOI を入れてください")
    state = load(d)
    existing = next((cid for cid, s in state["sources"].items() if s["url"] == url), None)
    if existing:
        return existing
    row = next((r for r in store.source_rows(d) if str(r.get("no")) == str(no)), {})
    source = {"id": "x", "url": url, "memo": "", "context": str(row.get("block_text") or row.get("sentence") or "")[:900]}
    item = describe([source])["x"]
    made = {}

    def change(s):
        made["id"] = f"s{max([int(cid[1:]) for cid in s['sources']] or [0]) + 1}"
        s["sources"][made["id"]] = {**item, "added": True}
    _save(d, change)
    return made["id"]


def edit(d, cid, caption, description):
    """表記を手で直す。ほかの場面で使う時も、直した形になる。"""
    clean = lambda value: re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))).strip()[:500]
    caption = re.sub(r"^出典[:：]\s*", "", clean(caption))
    description = re.sub(r"^概要欄[:：]\s*", "", clean(description))
    if not caption or not description:
        raise CitationError("動画内の表記と概要欄の両方を入れてください")

    def change(state):
        if cid not in state["sources"]:
            raise CitationError("この出典が見つかりません。画面を読み込み直してください")
        state["sources"][cid].update(caption=caption, description=description, edited=True, ready=True, check=[])
    _save(d, change)


def insert(d, items):
    """選んだ出典を、場面の編集指示の後ろに足す。書いてある指示は変えない。戻り値 (足した場面の数, 入らなかった場面)。"""
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        raise CitationError("出典を選んでください")
    sources = load(d)["sources"]
    with store.LOCK:
        lib = store.load_library(d)
        rows = {str(row["no"]): row for row in store.source_rows(d)}
        done, full = 0, []
        for item in items:
            no = str(item.get("no")) if isinstance(item, dict) else ""
            ids = item.get("ids") if isinstance(item, dict) else None
            if no not in rows or not isinstance(ids, list) or not ids or any(cid not in sources for cid in ids):
                raise CitationError("場面か出典が見つかりません。画面を読み込み直してください")
            if any(not sources[cid]["caption"] or not sources[cid]["description"] for cid in ids):
                raise CitationError("まだ表記ができていない出典があります。「書き方を直す」から書いてください")
            used = store.current_notes(lib, no, store.display_mode(rows[no], lib))
            # 画像が2枚以上の場面では、押した画像の指示へ入れる
            place = next((entry for entry in used if entry[1] == item.get("candidate_id")), used[0])
            blocks = [text for text in (block(sources[cid]) for cid in ids)
                      if not any(text in notes.get(key, "") for notes, key in used)]
            try:
                if store.add_citations(*place, blocks):
                    store.remember_citations(d, lib, no)
                    done += 1
            except ValueError:
                full.append(no)
        if done:
            store.commit_library(d, lib, "citations", {"scenes": done})
    return done, full
