import asyncio
import hashlib
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, urldefrag

import aiosqlite
import httpx

logger = logging.getLogger("sports-intelligence.injury-sources")

SOURCES = {
    # Official league injury / availability pages and newsrooms.
    # NBA's official PDF feed is parsed into player/team/status rows below.
    "nba_official": "https://www.nba.com/players/injury-report",
    "g_league_official": "https://gleague.nba.com/news",
    "eurocup_official": "https://www.euroleaguebasketball.net/eurocup/news/",
    "liga_femenina_spain_official": "https://www.feb.es/",
    "ncaa_women_official": "https://www.ncaa.com/news/basketball-women/d1/rss.xml",
    "acb_official": "https://acb.com/es/liga/noticias",
    "nbl_official": "https://nbl.com.au/news",
    "lba_official": "https://www.legabasket.it/",
    "euroleague_official": "https://www.euroleaguebasketball.net/euroleague/news/",
    "wnba_official": "https://www.wnba.com/wnba-injury-report",
    "fiba_official": "https://www.fiba.basketball/news",
    "ncaa_official": "https://www.ncaa.com/news/basketball-men/d1/rss.xml",
    "bbl_germany_official": "https://www.easycredit-bbl.de/",
    "lnb_france_official": "https://www.lnb.fr/fr/",
    "tbf_turkey_official": "https://www.tbf.org.tr/ligler/tbsl/haberler",
    "esake_greece_official": "https://www.esake.gr/",
    "lkl_lithuania_official": "https://lkl.lt/straipsniai",
    "bleague_japan_official": "https://www.bleague.jp/en/",
    "kbl_korea_official": "https://kbl.or.kr/",
    "bnxt_official": "https://bnxtleague.com/",
    "aba_official": "https://www.aba-liga.com/",
    "bsn_puerto_rico_official": "https://www.bsnpr.com/",
    "nbb_brazil_official": "https://lnb.com.br/",
    "pba_philippines_official": "https://pba.ph/",
    "winner_league_israel_official": "https://basket.co.il/",
    "plk_poland_official": "https://plk.pl/aktualnosci",
    "estlatbl_official": "https://www.estlatbl.com/en/press-releases-and-news",
    "fpb_portugal_official": "https://www.fpb.pt/",
    # Europe: domestic top divisions, second tiers and national federations.
    "feb_spain_official": "https://www.feb.es/",
    "proa_germany_official": "https://www.2basketballbundesliga.de/",
    "tbf_turkey_tbl_official": "https://www.tbf.org.tr/",
    "kls_serbia_official": "https://kls.rs/",
    "hks_croatia_official": "https://www.hks-cbf.hr/",
    "kzs_slovenia_official": "https://www.kzs.si/",
    "czech_nbl_official": "https://www.nbl.basketball/",
    "slovak_sbl_official": "https://www.slovakbasket.sk/",
    "frb_belgium_official": "https://www.basketballbelgium.be/",
    "basketball_england_official": "https://www.basketballengland.co.uk/",
    "bbl_uk_official": "https://www.superleaguebasketballm.co.uk/",
    "korisliiga_finland_official": "https://www.basket.fi/",
    "basketball_sweden_official": "https://www.basket.se/",
    "basketball_norway_official": "https://www.basket.no/",
    "basketball_denmark_official": "https://www.basket.dk/",
    "basketball_iceland_official": "https://www.kki.is/",
    "basketball_hungary_official": "https://hunbasket.hu/",
    "basketball_romania_official": "https://www.frbaschet.ro/",
    "basketball_bulgaria_official": "https://www.basketball.bg/",
    "basketball_switzerland_official": "https://swiss.basketball/",
    "basketball_austria_official": "https://www.basketballaustria.at/",
    "basketball_ukraine_official": "https://fbu.ua/",
    # Asia-Pacific: professional leagues and national federations.
    "cba_china_official": "https://www.cbaleague.com/",
    "iblj_indonesia_official": "https://iblindonesia.com/",
    "wnbl_australia_official": "https://wnbl.basketball/",
    "nznbl_official": "https://nznbl.basketball/",
    "vba_vietnam_official": "https://vba.vn/",
    "t1_league_taiwan_official": "https://t1league.basketball/",
    "p_league_taiwan_official": "https://pleagueofficial.com/",
    "wkbl_korea_official": "https://www.wkbl.or.kr/",
    "basketball_india_official": "https://www.basketballfederationindia.org/",
    "basketball_malaysia_official": "https://mbb.org.my/",
    "basketball_thailand_official": "https://www.bsat.or.th/",
    "basketball_mongolia_official": "https://www.mongolbasket.mn/",
    # Americas and Africa: domestic leagues and regional competitions.
    "lnb_argentina_official": "https://www.laliganacional.com.ar/",
    "spb_venezuela_official": "https://www.spb.com.ve/",
    "lub_uruguay_official": "https://www.fubb.org.uy/",
    "lnb_chile_official": "https://www.lnbchile.com/",
    "lnbp_mexico_official": "https://www.lnbp.mx/",
    "lnb_colombia_official": "https://fecolcesto.org/",
    "lnb_dominican_official": "https://lnb.com.do/",
    "cebl_canada_official": "https://www.cebl.ca/",
    "bal_africa_official": "https://bal.nba.com/",
    "fiba_americas_official": "https://www.fiba.basketball/americas",
    "fiba_europe_official": "https://www.fiba.basketball/europe",
    "fiba_asia_official": "https://www.fiba.basketball/asia",
    "fiba_africa_official": "https://www.fiba.basketball/africa",
    # Independent basketball reporting used as corroboration / fallback.
    "proballers": "https://www.proballers.com/",
    "realgm": "https://basketball.realgm.com/",
    "basketnews": "https://basketnews.com/",
    "basketballsphere": "https://basketballsphere.com/",
    "dailyil": "https://dailyil.com/",
    "eurohoops": "https://www.eurohoops.net/en/",
    "sportando": "https://sportando.basketball/en/",
    "basketball_com_au": "https://www.basketball.com.au/news/nbl-injury-report",
}
BASKETBALL = re.compile(
    r"\b(basketball|nba|wnba|euroleague|eurocup|ncaa|fiba|acb|liga endesa|nbl|cba|basket|hoops)\b",
    re.I,
)
INJURY = re.compile(
    r"\b(injur(?:y|ies|ed)|ruled out|will miss|misses|questionable|doubtful|day.to.day|"
    r"availability|sidelined|return(?:s|ing)? from|medical|illness|suspension|ankle|\bout\b|"
    r"knee|hamstring|concussion|fracture|strain|surgery|kontuzj|uraz|absenc|powr[oó]t do gry|"
    r"infortun|indisponib|assent|bless|forfait|verletzt|verletzung|fehlt|fraglich|sakat|"
    r"lesi[oó]n|lesionad|baja|ausente|desfalque|les[aã]o|fora|traum|ne[zž]ais|praleis|susi[zž]eid)\b",
    re.I,
)
ARTICLE_PATH = re.compile(
    r"(injur|health|availability|roster|news|report|player|basket|nba|euroleague|"
    r"lba-gallery|liga/noticias|parte-medico|parte-m[eé]dico|lesion|bajas|absent|aktualnosci|noticia|les[aã]o|desfalque)",
    re.I,
)
MAX_URLS = 160
MAX_OFFICIAL_URLS = 60
MAX_ARTICLES_PER_SOURCE = 50
REALGM_RSS = "https://basketball.realgm.com/rss/wiretap/15/0.xml"
USER_AGENT = "SportsIntelligenceInjuryResearch/1.0 (+https://gib-production.up.railway.app)"


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = []
        self.text = []
        self.links = []
        self.meta = {}
        self.in_title = False
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag in {"script", "style", "noscript", "svg"}:
            self.skip_depth += 1
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").casefold()
            if key and attrs.get("content"):
                self.meta[key] = attrs["content"].strip()
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in {"script", "style", "noscript", "svg"} and self.skip_depth:
            self.skip_depth -= 1

    def handle_data(self, data):
        value = " ".join((data or "").split())
        if not value:
            return
        if self.in_title:
            self.title.append(value)
        if not self.skip_depth:
            self.text.append(value)


class BasketballInjurySources:
    """Official league injury reports and independent basketball injury evidence."""

    NBA_TEAMS = (
        "Atlanta Hawks", "Boston Celtics", "Brooklyn Nets", "Charlotte Hornets",
        "Chicago Bulls", "Cleveland Cavaliers", "Dallas Mavericks", "Denver Nuggets",
        "Detroit Pistons", "Golden State Warriors", "Houston Rockets", "Indiana Pacers",
        "LA Clippers", "Los Angeles Clippers", "Los Angeles Lakers", "Memphis Grizzlies",
        "Miami Heat", "Milwaukee Bucks", "Minnesota Timberwolves", "New Orleans Pelicans",
        "New York Knicks", "Oklahoma City Thunder", "Orlando Magic", "Philadelphia 76ers",
        "Phoenix Suns", "Portland Trail Blazers", "Sacramento Kings", "San Antonio Spurs",
        "Toronto Raptors", "Utah Jazz", "Washington Wizards",
    )

    def __init__(self, database_path: str):
        self.database_path = database_path
        self._lock = asyncio.Lock()
        self._status = {
            name: {
                "source": name, "root_url": root, "enabled": True,
                "source_type": "official_league" if name.endswith("_official") else "independent_media",
                "last_attempt_at": None, "last_success_at": None,
                "discovered_urls": 0, "pages_checked": 0,
                "basketball_pages": 0, "injury_articles": 0, "error": None,
            }
            for name, root in SOURCES.items()
        }

    async def init(self):
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("""
                CREATE TABLE IF NOT EXISTS injury_source_articles (
                    url_hash TEXT PRIMARY KEY, source TEXT NOT NULL, url TEXT NOT NULL,
                    title TEXT NOT NULL, description TEXT NOT NULL, published_at TEXT,
                    fetched_at TEXT NOT NULL, content_text TEXT NOT NULL
                )
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_injury_source_articles_source
                ON injury_source_articles(source, fetched_at)
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS injury_player_reports (
                    evidence_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    url TEXT NOT NULL,
                    team_name TEXT NOT NULL,
                    player_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    matchup TEXT,
                    report_date TEXT,
                    fetched_at TEXT NOT NULL
                )
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_injury_player_reports_team
                ON injury_player_reports(team_name, fetched_at)
            """)

            await db.commit()

    @staticmethod
    def _same_host(url: str, root: str) -> bool:
        a = urlparse(url).netloc.casefold().removeprefix("www.")
        b = urlparse(root).netloc.casefold().removeprefix("www.")
        return bool(a and a == b)

    @classmethod
    def _clean_url(cls, base: str, href: str) -> str | None:
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            return None
        url = urldefrag(urljoin(base, href))[0]
        if urlparse(url).scheme not in {"http", "https"} or not cls._same_host(url, base):
            return None
        if urlparse(url).path.casefold().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf", ".zip")):
            return None
        return url

    async def _get(self, client: httpx.AsyncClient, url: str) -> httpx.Response:
        response = await client.get(url, headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        return response

    async def _discover(self, client: httpx.AsyncClient, root: str) -> list[str]:
        root = root.rstrip("/") + "/"
        parsed_root = urlparse(root)
        site_root = f"{parsed_root.scheme}://{parsed_root.netloc}/"
        sitemap_urls = [urljoin(site_root, "sitemap.xml"), urljoin(site_root, "sitemap_index.xml")]
        try:
            robots = await self._get(client, urljoin(site_root, "robots.txt"))
            sitemap_urls.extend(
                line.split(":", 1)[1].strip()
                for line in robots.text.splitlines()
                if line.casefold().startswith("sitemap:")
            )
        except Exception:
            pass

        candidates = [root]
        seen_sitemaps = set()
        for sitemap in sitemap_urls:
            if sitemap in seen_sitemaps or len(seen_sitemaps) >= 12:
                continue
            seen_sitemaps.add(sitemap)
            try:
                response = await self._get(client, sitemap)
                locs = re.findall(r"<loc[^>]*>\s*(.*?)\s*</loc>", response.text, re.I | re.S)
                for loc in locs[:MAX_URLS]:
                    loc = loc.replace("&amp;", "&").strip()
                    if not self._same_host(loc, root):
                        continue
                    if urlparse(loc).path.casefold().endswith(".xml"):
                        if loc in seen_sitemaps or len(seen_sitemaps) >= 12:
                            continue
                        seen_sitemaps.add(loc)
                        try:
                            child = await self._get(client, loc)
                            child_locs = re.findall(r"<loc[^>]*>\s*(.*?)\s*</loc>", child.text, re.I | re.S)
                            candidates.extend(x.replace("&amp;", "&").strip() for x in child_locs[:MAX_URLS])
                        except Exception:
                            continue
                    else:
                        candidates.append(loc)
            except Exception:
                continue

        # The homepage is the minimum health check for this source. If it
        # cannot be reached, surface a source error instead of reporting a
        # successful zero-result crawl.
        response = await self._get(client, root)
        page = _Page()
        page.feed(response.text)
        for href in page.links:
            url = self._clean_url(root, href)
            if url and ARTICLE_PATH.search(urlparse(url).path):
                candidates.append(url)

        unique = []
        seen = set()
        for item in candidates:
            url = self._clean_url(root, item)
            if url and url not in seen:
                seen.add(url)
                unique.append(url)
        unique.sort(key=lambda x: (0 if x.rstrip("/") == root.rstrip("/") else 1,
                                   0 if ARTICLE_PATH.search(urlparse(x).path) else 1, len(x)))
        limit = MAX_OFFICIAL_URLS if any(
            root_name.endswith("_official") and root_name in self._status
            and self._status[root_name]["root_url"].rstrip("/") == root.rstrip("/")
            for root_name in self._status
        ) else MAX_URLS
        return unique[:limit]

    @staticmethod
    def _parse(url: str, html: str) -> dict:
        page = _Page()
        page.feed(html)
        title = page.meta.get("og:title") or page.meta.get("twitter:title") or " ".join(page.title)
        description = (
            page.meta.get("og:description") or page.meta.get("description")
            or page.meta.get("twitter:description") or ""
        )
        published = (
            page.meta.get("article:published_time") or page.meta.get("datepublished")
            or page.meta.get("date") or page.meta.get("pubdate")
        )
        return {
            "url": url, "title": title[:500].strip(),
            "description": description[:1500].strip(),
            "published_at": published[:80] if published else None,
            "content_text": " ".join(page.text)[:20000],
        }

    @classmethod
    def _parse_nba_pdf_text(cls, text: str, report_date: str | None = None) -> list[dict]:
        """Parse NBA's official PDF table while preserving team/player/status association."""
        status_values = {"out", "doubtful", "questionable", "probable", "available"}
        team_names = sorted(cls.NBA_TEAMS, key=len, reverse=True)
        rows = []
        current_team = None
        current_matchup = None
        pending_player = None
        pending_status = None

        def save(reason: str = ""):
            nonlocal pending_player, pending_status
            if pending_player and pending_status and current_team:
                last, first = [part.strip() for part in pending_player.split(",", 1)]
                rows.append({
                    "team": current_team,
                    "player": f"{first} {last}".strip(),
                    "status": pending_status,
                    "reason": reason.strip()[:500],
                    "matchup": current_matchup,
                    "report_date": report_date,
                })
            pending_player = None
            pending_status = None

        for raw in str(text or "").splitlines():
            line = " ".join(raw.split()).strip()
            if not line:
                continue
            matchup = re.search(r"\b([A-Z]{3}@[A-Z]{3})\b", line)
            if matchup:
                current_matchup = matchup.group(1)
            team_found = next((name for name in team_names if name.casefold() in line.casefold()), None)
            tail = line
            if team_found:
                current_team = team_found
                tail = line[line.casefold().find(team_found.casefold()) + len(team_found):].strip()
            if not tail:
                continue

            combined = re.match(
                r"^([A-Z][A-Za-zÀ-ÿ.'’\- ]+,\s*[A-Z][A-Za-zÀ-ÿ.'’\- ]+?)\s+"
                r"(Out|Doubtful|Questionable|Probable|Available)\b\s*(.*)$",
                tail, re.I,
            )
            if combined and current_team:
                save()
                pending_player = combined.group(1).strip()
                pending_status = combined.group(2).title()
                save(combined.group(3))
                continue

            player_only = re.fullmatch(
                r"([A-Z][A-Za-zÀ-ÿ.'’\- ]+,\s*[A-Z][A-Za-zÀ-ÿ.'’\- ]+)",
                tail,
            )
            if player_only:
                save()
                pending_player = player_only.group(1).strip()
                continue
            if pending_player and tail.casefold() in status_values:
                pending_status = tail.title()
                continue
            if pending_player and pending_status:
                save(tail)
                continue

        save()
        unique = {}
        for row in rows:
            key = (row["team"].casefold(), row["player"].casefold())
            unique[key] = row
        return list(unique.values())

    async def _scrape_rss_source(self, client: httpx.AsyncClient, name: str, root: str) -> dict:
        status = self._status[name]
        status.update({
            "last_attempt_at": datetime.now(timezone.utc).isoformat(),
            "discovered_urls": 0, "pages_checked": 0,
            "basketball_pages": 0, "injury_articles": 0, "error": None,
        })
        try:
            response = await self._get(client, root)
            feed = ET.fromstring(response.text)
            entries = feed.findall(".//item")
            status["discovered_urls"] = len(entries)
            now = datetime.now(timezone.utc).isoformat()
            articles = []
            for item in entries[:MAX_URLS]:
                title = (item.findtext("title") or "").strip()
                description = (item.findtext("description") or "").strip()
                url = (item.findtext("link") or "").strip()
                published = (item.findtext("pubDate") or "").strip() or None
                parser = _Page()
                parser.feed(description)
                clean_description = " ".join(parser.text)[:1500]
                sample = f"{title} {clean_description}"
                status["pages_checked"] += 1
                status["basketball_pages"] += 1
                if url and title and INJURY.search(sample):
                    articles.append({
                        "url": url, "title": title[:500],
                        "description": clean_description,
                        "published_at": published[:80] if published else None,
                        "content_text": clean_description[:20000],
                    })
                    status["injury_articles"] += 1
                if len(articles) >= MAX_ARTICLES_PER_SOURCE:
                    break
            async with aiosqlite.connect(self.database_path, timeout=30) as db:
                await db.execute("PRAGMA busy_timeout=30000")
                for article in articles:
                    digest = hashlib.sha256(article["url"].encode("utf-8")).hexdigest()
                    await db.execute("""
                        INSERT INTO injury_source_articles
                            (url_hash, source, url, title, description, published_at, fetched_at, content_text)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(url_hash) DO UPDATE SET
                            title=excluded.title, description=excluded.description,
                            published_at=COALESCE(excluded.published_at, injury_source_articles.published_at),
                            fetched_at=excluded.fetched_at, content_text=excluded.content_text
                    """, (digest, name, article["url"], article["title"], article["description"],
                          article["published_at"], now, article["content_text"]))
                await db.commit()
            status["last_success_at"] = now
        except Exception as exc:
            status["error"] = str(exc)[:300]
            logger.warning("Basketball injury RSS source failed (%s): %s", name, status["error"])
        return dict(status)

    async def _scrape_nba_official(self, client: httpx.AsyncClient, root: str) -> dict:
        status = self._status["nba_official"]
        status.update({
            "last_attempt_at": datetime.now(timezone.utc).isoformat(),
            "discovered_urls": 0, "pages_checked": 0,
            "basketball_pages": 0, "injury_articles": 0,
            "parsed_player_rows": 0, "error": None,
        })
        try:
            page_response = await self._get(client, root)
            page = _Page()
            page.feed(page_response.text)
            pdf_urls = []
            for href in page.links:
                url = urljoin(root, href)
                parsed = urlparse(url)
                if (
                    parsed.netloc.casefold().endswith("ak-static.cms.nba.com")
                    and "injury-report_" in parsed.path.casefold()
                    and parsed.path.casefold().endswith(".pdf")
                    and url not in pdf_urls
                ):
                    pdf_urls.append(url)
            def pdf_report_timestamp(url: str) -> float:
                filename = urlparse(url).path.rsplit("/", 1)[-1]
                match = re.search(
                    r"Injury-Report_(\d{4}-\d{2}-\d{2})_(\d{2}_\d{2})(AM|PM)",
                    filename, re.I,
                )
                if not match:
                    return 0.0
                try:
                    return datetime.strptime(
                        f"{match.group(1)}{match.group(2)}{match.group(3).upper()}",
                        "%Y-%m-%d%I_%M%p",
                    ).replace(tzinfo=timezone.utc).timestamp()
                except ValueError:
                    return 0.0

            # NBA page lists many reports oldest-first within a date; fetch
            # only the newest two so the latest status wins and refresh stays fast.
            pdf_urls.sort(key=pdf_report_timestamp, reverse=True)
            pdf_urls = pdf_urls[:2]
            status["discovered_urls"] = len(pdf_urls)
            logger.info("Official NBA injury page exposed %s PDF report links.", len(pdf_urls))
            now = datetime.now(timezone.utc).isoformat()
            stored_rows = 0
            errors = []
            async with aiosqlite.connect(self.database_path, timeout=30) as db:
                await db.execute("PRAGMA busy_timeout=30000")
                for url in pdf_urls:
                    filename = urlparse(url).path.rsplit("/", 1)[-1]
                    try:
                        logger.info("Fetching official NBA injury report PDF: %s", url)
                        # NBA's static PDF host is intermittently slow from cloud
                        # regions. Give the PDF its own longer timeout and retry
                        # transient transport/5xx failures without slowing other sources.
                        response = None
                        last_pdf_error = None
                        for attempt in range(3):
                            try:
                                response = await client.get(
                                    url,
                                    headers={"User-Agent": USER_AGENT, "Accept": "application/pdf"},
                                    timeout=httpx.Timeout(75.0, connect=15.0, read=65.0),
                                )
                                response.raise_for_status()
                                break
                            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as pdf_exc:
                                last_pdf_error = pdf_exc
                                retryable = (
                                    not isinstance(pdf_exc, httpx.HTTPStatusError)
                                    or pdf_exc.response.status_code >= 500
                                    or pdf_exc.response.status_code == 429
                                )
                                if attempt >= 2 or not retryable:
                                    raise
                                await asyncio.sleep(1.5 * (attempt + 1))
                        if response is None:
                            raise last_pdf_error or RuntimeError("NBA PDF download failed")
                        from io import BytesIO
                        from pypdf import PdfReader
                        reader = PdfReader(BytesIO(response.content))
                        pdf_text = "\n".join(pdf_page.extract_text() or "" for pdf_page in reader.pages)
                        match = re.search(
                            r"Injury-Report_(\d{4}-\d{2}-\d{2})_(\d{2}_\d{2})(AM|PM)",
                            filename, re.I,
                        )
                        report_date = None
                        if match:
                            try:
                                report_date = datetime.strptime(
                                    f"{match.group(1)}{match.group(2)}{match.group(3).upper()}",
                                    "%Y-%m-%d%I_%M%p",
                                ).isoformat()
                            except ValueError:
                                report_date = None
                        parsed_rows = self._parse_nba_pdf_text(pdf_text, report_date)
                        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
                        title = f"NBA Official Injury Report {filename}"
                        await db.execute("""
                            INSERT INTO injury_source_articles
                                (url_hash, source, url, title, description, published_at, fetched_at, content_text)
                            VALUES (?, 'nba_official', ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(url_hash) DO UPDATE SET
                                title=excluded.title, description=excluded.description,
                                published_at=COALESCE(excluded.published_at, injury_source_articles.published_at),
                                fetched_at=excluded.fetched_at, content_text=excluded.content_text
                        """, (digest, url, title, "Official NBA player availability report",
                              report_date, now, pdf_text[:20000]))
                        for row in parsed_rows:
                            key = hashlib.sha256(
                                f"{url}|{row['team']}|{row['player']}".encode("utf-8")
                            ).hexdigest()
                            await db.execute("""
                                INSERT INTO injury_player_reports
                                    (evidence_key, source, url, team_name, player_name, status, reason, matchup, report_date, fetched_at)
                                VALUES (?, 'nba_official', ?, ?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(evidence_key) DO UPDATE SET
                                    status=excluded.status, reason=excluded.reason,
                                    report_date=excluded.report_date, fetched_at=excluded.fetched_at
                            """, (key, url, row["team"], row["player"], row["status"],
                                  row["reason"], row["matchup"], row["report_date"], now))
                        stored_rows += len(parsed_rows)
                        status["pages_checked"] += 1
                        status["basketball_pages"] += 1
                        status["injury_articles"] += 1
                    except Exception as exc:
                        error = f"{filename}: {type(exc).__name__}: {exc}"
                        errors.append(error)
                        logger.exception("Skipping failed NBA injury PDF (%s): %r", filename, exc)
                        continue
                await db.commit()
            status["parsed_player_rows"] = stored_rows
            if status["pages_checked"]:
                status["last_success_at"] = now
            if errors:
                status["error"] = "; ".join(errors)[:300]
            elif not pdf_urls:
                status["error"] = "No official NBA PDF report links found on the league page."
        except Exception as exc:
            status["error"] = f"{type(exc).__name__}: {exc}"[:300]
            logger.exception("Official NBA injury PDF scrape failed (%s): %r", type(exc).__name__, exc)
        return dict(status)

    async def structured_records_for_teams(self, team_names: list[str]) -> list[dict]:
        if not team_names:
            return []
        wanted = {self._normalized_match_text(name) for name in team_names if name}
        cutoff = datetime.now(timezone.utc).timestamp() - 48 * 60 * 60
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute("""
                SELECT source, url, team_name, player_name, status, reason, matchup, report_date, fetched_at
                FROM injury_player_reports
                ORDER BY report_date DESC, fetched_at DESC
                LIMIT 2000
            """)).fetchall()
        output = {}
        for row in rows:
            if self._normalized_match_text(row["team_name"]) not in wanted:
                continue
            try:
                fetched = datetime.fromisoformat(str(row["fetched_at"]).replace("Z", "+00:00")).timestamp()
                if fetched < cutoff:
                    continue
            except Exception:
                pass
            key = (self._normalized_match_text(row["team_name"]), self._normalized_match_text(row["player_name"]))
            if key in output:
                continue
            output[key] = {
                "player": {"name": row["player_name"]},
                "team": {"name": row["team_name"]},
                "status": row["status"],
                "reason": row["reason"],
                "_league_name": "NBA",
                "_source": row["source"],
                "_source_published_at": row["report_date"],
                "_source_matchup": row["matchup"],
                "_evidence_confidence": 1.0,
            }
        return list(output.values())

    async def _scrape_realgm_rss(self, client: httpx.AsyncClient) -> dict:
        status = self._status["realgm"]
        status.update({
            "last_attempt_at": datetime.now(timezone.utc).isoformat(),
            "discovered_urls": 0, "pages_checked": 0,
            "basketball_pages": 0, "injury_articles": 0, "error": None,
        })
        try:
            # RealGM's homepage blocks the crawler with HTTP 403, while its
            # official Wiretap RSS endpoint remains the supported public feed.
            response = await self._get(client, REALGM_RSS)
            root = ET.fromstring(response.text)
            entries = root.findall(".//item")
            status["discovered_urls"] = len(entries)
            status["pages_checked"] = len(entries)
            now = datetime.now(timezone.utc).isoformat()
            articles = []
            for item in entries:
                title = (item.findtext("title") or "").strip()
                description = (item.findtext("description") or "").strip()
                url = (item.findtext("link") or "").strip()
                published = (item.findtext("pubDate") or "").strip() or None
                parser = _Page()
                parser.feed(description)
                clean_description = " ".join(parser.text)[:1500]
                clean_content = " ".join(parser.text)[:20000]
                sample = f"{title} {clean_description} {clean_content}"
                if not url or not title:
                    continue
                status["basketball_pages"] += 1
                if INJURY.search(sample):
                    status["injury_articles"] += 1
                    articles.append({
                        "url": url, "title": title[:500],
                        "description": clean_description,
                        "published_at": published[:80] if published else None,
                        "content_text": clean_content,
                    })
                if len(articles) >= MAX_ARTICLES_PER_SOURCE:
                    break
            async with aiosqlite.connect(self.database_path, timeout=30) as db:
                await db.execute("PRAGMA busy_timeout=30000")
                for article in articles:
                    digest = hashlib.sha256(article["url"].encode("utf-8")).hexdigest()
                    await db.execute("""
                        INSERT INTO injury_source_articles
                            (url_hash, source, url, title, description, published_at, fetched_at, content_text)
                        VALUES (?, 'realgm', ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(url_hash) DO UPDATE SET
                            title=excluded.title, description=excluded.description,
                            published_at=COALESCE(excluded.published_at, injury_source_articles.published_at),
                            fetched_at=excluded.fetched_at, content_text=excluded.content_text
                    """, (digest, article["url"], article["title"], article["description"],
                          article["published_at"], now, article["content_text"]))
                await db.commit()
            status["last_success_at"] = now
        except Exception as exc:
            status["error"] = str(exc)[:300]
            logger.warning("Basketball injury source failed (realgm RSS): %s", status["error"])
        return dict(status)

    async def _scrape_one(self, client: httpx.AsyncClient, name: str, root: str) -> dict:
        if name == "nba_official":
            return await self._scrape_nba_official(client, root)
        if name in {"ncaa_official", "ncaa_women_official"}:
            return await self._scrape_rss_source(client, name, root)
        if name == "realgm":
            return await self._scrape_realgm_rss(client)
        status = self._status[name]
        status.update({
            "last_attempt_at": datetime.now(timezone.utc).isoformat(),
            "discovered_urls": 0, "pages_checked": 0,
            "basketball_pages": 0, "injury_articles": 0, "error": None,
        })
        try:
            urls = await self._discover(client, root)
            status["discovered_urls"] = len(urls)
            now = datetime.now(timezone.utc).isoformat()
            articles = []
            page_semaphore = asyncio.Semaphore(3)

            async def fetch_article(url: str):
                async with page_semaphore:
                    try:
                        response = await self._get(client, url)
                        page = self._parse(url, response.text)
                        sample = f"{page['title']} {page['description']} {page['content_text'][:7000]}"
                        # Every registered domain is a curated basketball
                        # league, federation, or basketball newsroom. Do not
                        # require generic basketball keywords in player-specific
                        # injury stories; many headlines contain only names/status.
                        has_basketball = True
                        has_injury = bool(INJURY.search(sample))
                        return page, has_basketball, has_injury, None
                    except Exception as exc:
                        return None, False, False, exc

            # Fetch a bounded set concurrently. Sequential crawling made a
            # 70+ league registry exceed the 15-minute refresh interval.
            page_results = await asyncio.gather(*(fetch_article(url) for url in urls))
            for page, has_basketball, has_injury, error in page_results:
                if error:
                    logger.debug("Injury page fetch failed (%s): %s", name, str(error)[:160])
                    continue
                status["pages_checked"] += 1
                if has_basketball:
                    status["basketball_pages"] += 1
                if has_basketball and has_injury:
                    status["injury_articles"] += 1
                    articles.append(page)
                    if status["injury_articles"] >= MAX_ARTICLES_PER_SOURCE:
                        break

            async with aiosqlite.connect(self.database_path, timeout=30) as db:
                await db.execute("PRAGMA busy_timeout=30000")
                for article in articles:
                    digest = hashlib.sha256(article["url"].encode("utf-8")).hexdigest()
                    await db.execute("""
                        INSERT INTO injury_source_articles
                            (url_hash, source, url, title, description, published_at, fetched_at, content_text)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(url_hash) DO UPDATE SET
                            title=excluded.title, description=excluded.description,
                            published_at=COALESCE(excluded.published_at, injury_source_articles.published_at),
                            fetched_at=excluded.fetched_at, content_text=excluded.content_text
                    """, (
                        digest, name, article["url"], article["title"], article["description"],
                        article["published_at"], now, article["content_text"],
                    ))
                await db.commit()
            status["last_success_at"] = now
        except Exception as exc:
            status["error"] = str(exc)[:300]
            logger.warning("Basketball injury source failed (%s): %s", name, status["error"])
        return dict(status)

    async def refresh(self) -> dict:
        async with self._lock:
            timeout = httpx.Timeout(18.0, connect=8.0)
            limits = httpx.Limits(max_connections=8, max_keepalive_connections=4)
            async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
                semaphore = asyncio.Semaphore(4)

                async def scrape_limited(name: str, root: str) -> dict:
                    async with semaphore:
                        return await self._scrape_one(client, name, root)

                # Source failures are isolated. Concurrent source groups keep a
                # broad league registry practical within the 15-minute refresh cadence.
                results = await asyncio.gather(*(
                    scrape_limited(name, root) for name, root in SOURCES.items()
                ))
            articles_stored = await self.article_count()
            failed_sources = [
                f"{item.get('source') or item.get('name')}: {item.get('error')}"
                for item in results if item.get("error")
            ]
            logger.info(
                "Basketball injury source refresh complete: %s sources, %s stored articles, %s source failures.",
                len(results), articles_stored, len(failed_sources),
            )
            if failed_sources:
                logger.warning("Injury source failures: %s", "; ".join(failed_sources[:12]))
            return {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "sources": results,
                "articles_stored": articles_stored,
            }

    @staticmethod
    def _normalized_match_text(value: str) -> str:
        import unicodedata
        value = unicodedata.normalize("NFKD", str(value or ""))
        value = "".join(ch for ch in value if not unicodedata.combining(ch))
        return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()

    @classmethod
    def _status_near_player(cls, text: str, player_name: str) -> tuple[str, str] | None:
        normalized_text = cls._normalized_match_text(text)
        normalized_player = cls._normalized_match_text(player_name)
        if not normalized_player or len(normalized_player) < 5:
            return None
        pos = normalized_text.find(normalized_player)
        if pos < 0:
            return None
        snippet = normalized_text[max(0, pos - 320):pos + len(normalized_player) + 180]
        patterns = (
            (r"\b(out|ruled out|will miss|unavailable|sidelined|injured reserve|ir|ausfaellt|fehlt|"
             r"indisponible|indisponibile|indisponivel|infortunato|infortunata|assente|assenti|forfait|lesionado|baja|ausente|sakat|no jugara|fora|desfalque|"
             r"ne zais|nezaidzia|absent)\b", "Out"),
            (r"\b(doubtful|unlikely to play|fraglich|dudoso|duda|incertain)\b", "Doubtful"),
            (r"\b(questionable|game time decision|game time call|gtd|uncertain)\b", "Questionable"),
            (r"\b(day to day|daytoday)\b", "Day-to-day"),
            (r"\b(probable|expected to play|available|disponible|apto|recuperado)\b", "Probable"),
            (r"\b(return(?:ed|ing)?|back in action|cleared to play)\b", "Available"),
        )
        for pattern, status in patterns:
            if re.search(pattern, snippet, re.I):
                return status, snippet
        raw_pos = text.casefold().find(player_name.casefold())
        raw_snippet = text[max(0, raw_pos - 250):raw_pos + len(player_name) + 250] if raw_pos >= 0 else ""
        if re.search(r"欠場|負傷|出場できない", raw_snippet):
            return "Out", snippet
        if re.search(r"결장|부상|출전 불투명", raw_snippet):
            return "Out", snippet
        if INJURY.search(snippet):
            return "Injury reported", snippet
        return None

    async def records_for_match_candidates(self, candidates: list[dict]) -> list[dict]:
        """Join injury evidence to fixture teams, with a no-lineup article fallback."""
        if not candidates:
            return []
        cutoff = datetime.now(timezone.utc).timestamp() - 45 * 24 * 60 * 60
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute("""
                SELECT source, url, title, content_text, published_at, fetched_at
                FROM injury_source_articles
                ORDER BY fetched_at DESC
                LIMIT 3000
            """)).fetchall()

        team_leagues = {}
        players_by_team = {}
        for candidate in candidates:
            team = str(candidate.get("team") or "").strip()
            if not team:
                continue
            team_key = self._normalized_match_text(team)
            if not team_key:
                continue
            team_leagues[team_key] = {
                "name": team, "league": str(candidate.get("league") or "Unknown league"),
            }
            player = str(candidate.get("player") or "").strip()
            if len(player) >= 5:
                players_by_team.setdefault(team_key, {})[self._normalized_match_text(player)] = {
                    "name": player, "league": str(candidate.get("league") or "Unknown league"),
                }

        # Normalize each stored article once, then match it against the teams
        # and their known lineup players. The old implementation re-normalized
        # up to 3,000 full article bodies once per player (often tens of millions
        # of repeated operations on a cold cache).
        prepared = []
        for article in rows:
            published = str(article["published_at"] or article["fetched_at"] or "")
            try:
                article_time = datetime.fromisoformat(published.replace("Z", "+00:00")).timestamp()
            except Exception:
                article_time = None
            if article_time is not None and article_time < cutoff:
                continue
            text = f'{article["title"] or ""}. {article["content_text"] or ""}'
            normalized = self._normalized_match_text(text)
            if not normalized:
                continue
            mentioned = [key for key in team_leagues if key in normalized]
            prepared.append((article, text, normalized, mentioned))

        output = {}
        for article, text, normalized, mentioned in prepared:
            if not mentioned:
                continue
            source = str(article["source"])
            url = str(article["url"])
            for team_key in mentioned:
                team_info = team_leagues[team_key]
                for player_key, player_info in players_by_team.get(team_key, {}).items():
                    if player_key not in normalized:
                        continue
                    found = self._status_near_player(text, player_info["name"])
                    if not found:
                        continue
                    status, snippet = found
                    if len(mentioned) > 1 and team_key not in self._normalized_match_text(snippet):
                        continue
                    key = hashlib.sha256(
                        f"{source}|{url}|{player_key}|{team_key}|{status}".encode()
                    ).hexdigest()
                    output[key] = {
                        "player": {"name": player_info["name"]},
                        "team": {"name": team_info["name"]},
                        "status": status,
                        "reason": re.sub(r"\s+", " ", snippet).strip()[:320],
                        "_league_name": player_info["league"],
                        "_source": source,
                        "_source_published_at": article["published_at"],
                        "_evidence_confidence": 0.82 if source.endswith("_official") else 0.68,
                    }

        # Fallback for fixtures without lineups. A report must mention exactly
        # one team from the current fixture set and contain a named player next
        # to an explicit availability phrase. No player is guessed from a team.
        name_before = re.compile(
            r"\b([A-Z][A-Za-zÀ-ÿ.'’\-]+(?:\s+[A-Z][A-Za-zÀ-ÿ.'’\-]+){1,3})"
            r"\s+(?:is\s+|has been\s+|was\s+|remains\s+|will be\s+)?"
            r"(ruled out|will miss|out|questionable|doubtful|sidelined|injured|day[- ]to[- ]day|"
            r"unavailable|no jugar[aá]|lesionado|lesionada|baja|indisponible|fora|desfalque|"
            r"assente|out for|fällt aus|fehlt|forfait|infortunato|infortunata)\b",
            re.I,
        )
        name_after = re.compile(
            r"\b(?:ruled out|will miss|without|lost|no jugar[aá]|out for)\s+"
            r"([A-Z][A-Za-zÀ-ÿ.'’\-]+(?:\s+[A-Z][A-Za-zÀ-ÿ.'’\-]+){1,3})",
            re.I,
        )
        excluded = {
            "the team", "the game", "the season", "the league", "head coach",
            "medical staff", "injury report", "game time", "day to day",
            "the player", "the club", "the match",
        }
        for article in rows:
            published = str(article["published_at"] or article["fetched_at"] or "")
            try:
                article_time = datetime.fromisoformat(published.replace("Z", "+00:00")).timestamp()
            except Exception:
                article_time = None
            if article_time is not None and article_time < cutoff:
                continue
            source = str(article["source"])
            text = f'{article["title"] or ""}. {article["content_text"] or ""}'
            normalized = self._normalized_match_text(text)
            mentioned = [value for key, value in team_leagues.items() if key and key in normalized]
            if len(mentioned) != 1:
                continue
            team_info = mentioned[0]
            team_key = self._normalized_match_text(team_info["name"])
            for pattern in (name_before, name_after):
                for match in pattern.finditer(text):
                    player = re.sub(r"\s+", " ", match.group(1)).strip(" .,:;")
                    player_key = self._normalized_match_text(player)
                    if not player or not player[0].isupper():
                        continue
                    if player_key in excluded or player_key in team_leagues or len(player.split()) < 2:
                        continue
                    phrase = (
                        match.group(2).casefold()
                        if pattern is name_before
                        else match.group(0).casefold().split(player.casefold(), 1)[0].strip()
                    )
                    if any(term in phrase for term in ("ruled out", "will miss", "out", "without", "lost", "no jugar", "baja", "fora", "desfalque", "assente", "fehlt", "fällt aus", "forfait")):
                        status = "Out"
                    elif "questionable" in phrase:
                        status = "Questionable"
                    elif "doubtful" in phrase:
                        status = "Doubtful"
                    elif "day" in phrase:
                        status = "Day-to-day"
                    else:
                        status = "Injury reported"
                    snippet = text[max(0, match.start() - 180):min(len(text), match.end() + 180)]
                    key = hashlib.sha256(
                        f"{source}|{article['url']}|{player_key}|{team_key}|{status}".encode()
                    ).hexdigest()
                    output.setdefault(key, {
                        "player": {"name": player},
                        "team": {"name": team_info["name"]},
                        "status": status,
                        "reason": re.sub(r"\s+", " ", snippet).strip()[:320],
                        "_league_name": team_info["league"],
                        "_source": source,
                        "_source_published_at": article["published_at"],
                        "_evidence_confidence": 0.55 if source.endswith("_official") else 0.45,
                    })
        return list(output.values())

    async def article_count(self) -> int:
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            row = await (await db.execute("SELECT COUNT(*) FROM injury_source_articles")).fetchone()
        return int(row[0] if row else 0)

    async def status(self) -> dict:
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            rows = await (await db.execute("""
                SELECT source, COUNT(*), MAX(fetched_at)
                FROM injury_source_articles GROUP BY source
            """)).fetchall()
        stored = {row[0]: {"stored_articles": row[1], "latest_article_fetch": row[2]} for row in rows}
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            player_rows = await (await db.execute("""
                SELECT source, COUNT(*) FROM injury_player_reports GROUP BY source
            """)).fetchall()
        structured = {row[0]: row[1] for row in player_rows}
        sources = [
            {
                **current,
                **stored.get(name, {"stored_articles": 0, "latest_article_fetch": None}),
                "structured_player_rows": structured.get(name, 0),
            }
            for name, current in self._status.items()
        ]
        return {"sources": sources, "total_stored_articles": sum(x["stored_articles"] for x in sources)}

    async def articles(self, limit: int = 20, offset: int = 0, query: str = "", source: str = "") -> dict:
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        query = str(query or "").strip()[:160]
        source = str(source or "").strip()[:160]
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            db.row_factory = aiosqlite.Row
            where = []
            params = []
            if query:
                where.append("(title LIKE ? OR description LIKE ? OR content_text LIKE ? OR source LIKE ?)")
                needle = f"%{query}%"
                params.extend([needle, needle, needle, needle])
            if source:
                where.append("source = ?")
                params.append(source)
            clause = " WHERE " + " AND ".join(where) if where else ""
            total = (await (await db.execute(
                "SELECT COUNT(*) FROM injury_source_articles" + clause, params
            )).fetchone())[0]
            rows = await (await db.execute("""
                SELECT source, url, title, description, published_at, fetched_at
                FROM injury_source_articles
            """ + clause + """
                ORDER BY COALESCE(published_at, fetched_at) DESC, fetched_at DESC
                LIMIT ? OFFSET ?
            """, [*params, limit, offset])).fetchall()
        return {"articles": [dict(row) for row in rows], "total": total, "limit": limit, "offset": offset}
