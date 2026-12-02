#!/usr/bin/env python3
import argparse
import csv
from io import StringIO
import requests
import re
import sys
import os
import json
from email.utils import parsedate_to_datetime
import time
import threading
import shutil
from colorama import Fore, init
from datetime import datetime, timedelta
from multiprocessing.dummy import Pool as ThreadPool
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib.parse import urljoin, urlparse

OUTPUT_DIR = "Result"
DEFAULT_WORKERS = 20
DEFAULT_TOPSITE_WORKERS = 5
DEFAULT_REQUEST_TIMEOUT = 15
DEFAULT_KEYWORD_TIMEOUT = 20
DEFAULT_MAX_DATE_RANGE_DAYS = 31
DEFAULT_TRANCO_LIMIT = 10000
MAX_TRANCO_LIMIT = 1000000
MAX_WORKERS = 100
MAX_URLSCAN_RATE_LIMIT_RETRIES = 3
WORKER_COUNT = DEFAULT_WORKERS
EXCLUDED_DOMAINS = set()
ALLOWED_TLDS = None
MIN_DOMAIN_LENGTH = 0

REQUEST_TIMEOUT = DEFAULT_REQUEST_TIMEOUT
KEYWORD_TIMEOUT = DEFAULT_KEYWORD_TIMEOUT
MAX_DATE_RANGE_DAYS = DEFAULT_MAX_DATE_RANGE_DAYS

os.makedirs(OUTPUT_DIR, exist_ok=True)
init(autoreset=True)
RESULT_LOCK = threading.Lock()
OUTPUT_LOCK = threading.RLock()
PROXY_LOCK = threading.Lock()
PROXY_POOL = []
PROXY_INDEX = 0
RESULT_CACHE = {}
SESSION_LOCAL = threading.local()
all_pages_link = []
CHECKPOINT_LOCK = threading.Lock()
STATS_LOCK = threading.Lock()
STATS = {"new_domains": 0, "duplicates": 0, "errors": 0, "completed": 0}


class UrlscanRateLimitError(requests.RequestException):
    """Raised when URLScan asks the caller to slow down."""

    def __init__(self, message, retry_after=60):
        super().__init__(message)
        self.retry_after = retry_after

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def ResultPath(filename):
    return os.path.join(OUTPUT_DIR, filename)


def ConfigureOutputDirectory(path):
    global OUTPUT_DIR
    OUTPUT_DIR = os.path.abspath(os.path.expanduser(path))
    os.makedirs(OUTPUT_DIR, exist_ok=True)


def ConfigureRuntime(config):
    global REQUEST_TIMEOUT, KEYWORD_TIMEOUT, MAX_DATE_RANGE_DAYS, WORKER_COUNT
    global MIN_DOMAIN_LENGTH, EXCLUDED_DOMAINS, ALLOWED_TLDS

    ConfigureOutputDirectory(config.get("output_dir", OUTPUT_DIR))
    REQUEST_TIMEOUT = max(1, int(config.get("request_timeout", DEFAULT_REQUEST_TIMEOUT)))
    KEYWORD_TIMEOUT = max(1, int(config.get("keyword_timeout", DEFAULT_KEYWORD_TIMEOUT)))
    MAX_DATE_RANGE_DAYS = max(1, int(config.get("max_date_range_days", DEFAULT_MAX_DATE_RANGE_DAYS)))
    WORKER_COUNT = min(MAX_WORKERS, max(1, int(config.get("workers", DEFAULT_WORKERS))))
    MIN_DOMAIN_LENGTH = max(0, int(config.get("min_domain_length", 0)))
    exclusions = config.get("exclude_domains", [])
    if isinstance(exclusions, str):
        exclusions = [exclusions]
    if not isinstance(exclusions, (list, tuple)):
        raise ValueError("exclude_domains must be a string or a list of strings")
    EXCLUDED_DOMAINS = {
        domain for value in exclusions
        if (domain := NormalizeDomain(value))
    }
    configured_tlds = config.get("filter_tlds", [])
    if isinstance(configured_tlds, str):
        configured_tlds = [configured_tlds]
    if not isinstance(configured_tlds, (list, tuple)):
        raise ValueError("filter_tlds must be a string or a list of strings")
    configured_tlds = [str(value) for value in configured_tlds]
    ALLOWED_TLDS = set(ParseTlds(",".join(configured_tlds))) if configured_tlds else None


def LoadConfig(path):
    if not path:
        return {}
    with open(path, "r", encoding="utf-8") as config_handle:
        config = json.load(config_handle)
    if not isinstance(config, dict):
        raise ValueError("Config must contain a JSON object")
    return config


def GetHttpSession():
    session = getattr(SESSION_LOCAL, "session", None)
    if session is None:
        retry = Retry(
            total=2,
            connect=2,
            read=2,
            status=2,
            backoff_factor=0.5,
            status_forcelist=(502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        session = requests.Session()
        session.mount("http://", HTTPAdapter(max_retries=retry))
        session.mount("https://", HTTPAdapter(max_retries=retry))
        SESSION_LOCAL.session = session
    return session


def WriteOutput(message, end="\n", flush=True):
    with OUTPUT_LOCK:
        sys.stdout.write(message + end)
        if flush:
            sys.stdout.flush()


class ThreadSafeStream:
    def __init__(self, stream):
        self.stream = stream

    def write(self, value):
        with OUTPUT_LOCK:
            return self.stream.write(value)

    def flush(self):
        with OUTPUT_LOCK:
            return self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def InstallThreadSafeStdout():
    if not isinstance(sys.stdout, ThreadSafeStream):
        sys.stdout = ThreadSafeStream(sys.stdout)


def ParseRetryAfter(value, default=5, maximum=120):
    try:
        return min(maximum, max(1, int(value)))
    except (TypeError, ValueError):
        try:
            retry_time = parsedate_to_datetime(value)
            if retry_time.tzinfo is None:
                retry_time = retry_time.astimezone()
            seconds = int((retry_time - datetime.now().astimezone()).total_seconds())
            return min(maximum, max(1, seconds))
        except (TypeError, ValueError, OverflowError):
            return default


def LoadCheckpoint(path):
    if not path or not os.path.exists(path):
        return set()
    try:
        with open(path, "r", encoding="utf-8") as checkpoint_handle:
            data = json.load(checkpoint_handle)
        return set(data.get("completed", [])) if isinstance(data, dict) else set()
    except (OSError, ValueError, TypeError):
        return set()


def MarkCheckpoint(path, completed, key):
    if not path:
        return
    with CHECKPOINT_LOCK:
        completed.add(key)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        temporary_path = f"{path}.tmp"
        with open(temporary_path, "w", encoding="utf-8") as checkpoint_handle:
            json.dump({"completed": sorted(completed)}, checkpoint_handle, indent=2)
        os.replace(temporary_path, path)


def ExportResults(output_format, output_path=None):
    if output_format not in {"csv", "json"}:
        raise ValueError("Export format must be csv or json")
    output_path = output_path or ResultPath(f"export.{output_format}")
    metadata = {}
    domains = set()
    if os.path.isdir(OUTPUT_DIR):
        for filename in os.listdir(OUTPUT_DIR):
            full_path = os.path.join(OUTPUT_DIR, filename)
            if filename.endswith(".metadata.jsonl"):
                try:
                    with open(full_path, "r", encoding="utf-8") as metadata_handle:
                        for line in metadata_handle:
                            try:
                                row = json.loads(line)
                                metadata[row.get("domain", "")] = row
                            except ValueError:
                                continue
                except OSError:
                    continue
            elif filename.endswith(".txt"):
                try:
                    with open(full_path, "r", encoding="utf-8") as result_handle:
                        domains.update(
                            domain for line in result_handle
                            if (domain := NormalizeDomain(line))
                        )
                except OSError:
                    continue

    rows = []
    for domain in sorted(domains):
        if len(domain) < MIN_DOMAIN_LENGTH:
            continue
        if any(domain == excluded or domain.endswith(f".{excluded}") for excluded in EXCLUDED_DOMAINS):
            continue
        if ALLOWED_TLDS is not None and not any(
            domain == tld or domain.endswith(f".{tld}") for tld in ALLOWED_TLDS
        ):
            continue
        row = metadata.get(domain, {})
        rows.append({
            "domain": domain,
            "source": row.get("source", "existing result"),
            "query": row.get("query", ""),
            "found_at": row.get("found_at", ""),
            "validation": "not checked",
        })

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    if output_format == "json":
        with open(output_path, "w", encoding="utf-8") as export_handle:
            json.dump(rows, export_handle, ensure_ascii=False, indent=2)
    else:
        with open(output_path, "w", encoding="utf-8", newline="") as export_handle:
            writer = csv.DictWriter(export_handle, fieldnames=["domain", "source", "query", "found_at", "validation"])
            writer.writeheader()
            writer.writerows(rows)
    return len(rows), output_path


def ConfigureProxies(proxy_file):
    global PROXY_POOL, PROXY_INDEX
    proxies = []
    with open(proxy_file, "r", encoding="utf-8") as proxy_handle:
        for line in proxy_handle:
            value = line.strip()
            if not value or value.startswith("#"):
                continue
            if "://" not in value:
                value = f"http://{value}"
            if not value.startswith(("http://", "https://", "socks4://", "socks5://")):
                continue
            try:
                parsed = urlparse(value)
                if parsed.hostname:
                    parsed.port
                    proxies.append(value)
            except ValueError:
                continue

    with PROXY_LOCK:
        PROXY_POOL = list(dict.fromkeys(proxies))
        PROXY_INDEX = 0
    return len(PROXY_POOL)


def RequestGet(url, **kwargs):
    global PROXY_INDEX
    with PROXY_LOCK:
        proxy_count = len(PROXY_POOL)
        start_index = PROXY_INDEX
        PROXY_INDEX += 1

    attempts = max(1, proxy_count)
    last_response = None
    last_error = None
    for offset in range(attempts):
        proxy_url = None
        if proxy_count:
            with PROXY_LOCK:
                proxy_url = PROXY_POOL[(start_index + offset) % proxy_count]
        request_kwargs = dict(kwargs)
        if proxy_url:
            request_kwargs["proxies"] = {
                "http": proxy_url,
                "https": proxy_url,
            }
        try:
            response = GetHttpSession().get(url, **request_kwargs)
            if response.status_code == 429 and offset < attempts - 1:
                last_response = response
                continue
            return response
        except requests.RequestException as error:
            last_error = error
            if offset == attempts - 1:
                raise

    if last_response is not None:
        return last_response
    if last_error is not None:
        raise last_error
    raise requests.RequestException("Request failed without a response")


def NormalizeDomain(value):
    if not isinstance(value, str):
        return ""
    candidate = value.strip().lower()
    if not candidate:
        return ""

    candidate = re.sub(r"^[a-z][a-z0-9+.-]*://", "", candidate)
    candidate = candidate.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    candidate = candidate.rsplit("@", 1)[-1].rstrip(".")
    if candidate.startswith("*."):
        candidate = candidate[2:]

    try:
        hostname = urlparse(f"//{candidate}").hostname
        if not hostname:
            return ""
        domain = hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except (UnicodeError, ValueError):
        return ""

    if len(domain) > 253 or "." not in domain:
        return ""
    labels = domain.split(".")
    if any(
        not label
        or len(label) > 63
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
        for label in labels
    ):
        return ""
    if not re.fullmatch(r"[a-z]{2,63}|xn--[a-z0-9-]{2,59}", labels[-1]):
        return ""
    return domain


def LoadResultCache(path):
    cached = RESULT_CACHE.get(path)
    if cached is not None:
        return cached

    domains = set()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as result_handle:
            domains.update(
                domain
                for line in result_handle
                if (domain := NormalizeDomain(line))
            )
    RESULT_CACHE[path] = domains
    return domains


def AppendUniqueDomains(path, domains, source="unknown", query=""):
    candidates = list(dict.fromkeys(
        domain for value in domains
        if (domain := NormalizeDomain(value))
        and len(domain) >= MIN_DOMAIN_LENGTH
        and not any(domain == excluded or domain.endswith(f".{excluded}") for excluded in EXCLUDED_DOMAINS)
        and (ALLOWED_TLDS is None or any(domain == tld or domain.endswith(f".{tld}") for tld in ALLOWED_TLDS))
    ))
    if not candidates:
        return 0

    with RESULT_LOCK:
        existing = LoadResultCache(path)
        new_domains = [domain for domain in candidates if domain not in existing]
        if not new_domains:
            return 0
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        metadata_path = f"{path}.metadata.jsonl"
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(metadata_path, "a", encoding="utf-8") as metadata_handle:
            for domain in new_domains:
                metadata_handle.write(json.dumps({
                    "domain": domain,
                    "source": source,
                    "query": query,
                    "found_at": timestamp,
                }, ensure_ascii=False) + "\n")
        with open(path, "a", encoding="utf-8") as result_handle:
            result_handle.write("".join(f"{domain}\n" for domain in new_domains))
        existing.update(new_domains)
        with STATS_LOCK:
            STATS["new_domains"] += len(new_domains)
            STATS["duplicates"] += len(candidates) - len(new_domains)
        return len(new_domains)


def PrintRunSummary(started_at):
    elapsed = time.time() - started_at
    print(
        f"\nSummary: {STATS['new_domains']} new domains, "
        f"{STATS['duplicates']} duplicates, {STATS['errors']} errors "
        f"in {elapsed:.1f}s"
    )

def Banner():
    os.system("cls" if os.name == "nt" else "clear")
    artwork = """
                                                           
                        .:      .:.                        
                     .+=:        .=*=.                     
                   .*=.            .-*-.                   
                  .#=.              .:#+.                  
                  *#.                .=#:                  
                 .##.                .-#*.                 
                 .##:                .*#*.                 
                  ###:   .........  .=##:                  
                  .###=.:###***##=..*##*.                  
             ...:--=####*:.......-####*==-:..              
           .:###############*.###############*:            
         .-##*-... ..=#####+..:#####*-..   .-*##:          
        .+#=.       *+..*#*.   -##=..*:       .=#=         
        -*:.        =#=...:*-:=+....##.        .-*:        
       .*:.         .*#-..=#####:..*#-.         .=*        
       .+.           .=##::#####.=##:.           :*        
       ...             .-::#####.-:.             .:        
                         .+#####-.                         
                        .=###:###:.                        
           ....      ..:###*...###+...      ....           
           ..=--:..:=*###*.    .:####=:....:-=..           
              ..:=+++=:.          ..-=+++=:.               
                                                           
                                                           
"""
    terminal_width = shutil.get_terminal_size(fallback=(80, 24)).columns
    for line in artwork.splitlines():
        if line.strip():
            print(f"{Fore.LIGHTCYAN_EX}{line.center(terminal_width)}{Fore.RESET}")
        else:
            print()
    print(f"{Fore.LIGHTCYAN_EX}{'Created By X-Jama'.center(terminal_width)}{Fore.RESET}")


def Menu():
    started_at = time.time()
    Banner()
    menus = f"""
{Fore.LIGHTRED_EX}[{Fore.WHITE}1{Fore.LIGHTRED_EX}] {Fore.WHITE}Grabber By Date
{Fore.LIGHTRED_EX}[{Fore.WHITE}2{Fore.LIGHTRED_EX}] {Fore.WHITE}Grabber By KeyWord
{Fore.LIGHTRED_EX}[{Fore.WHITE}3{Fore.LIGHTRED_EX}] {Fore.WHITE}Grabber By TLD (azstats.org)
{Fore.LIGHTRED_EX}[{Fore.WHITE}4{Fore.LIGHTRED_EX}] {Fore.WHITE}Grabber By TLD (pagesinventory.com)
{Fore.LIGHTRED_EX}[{Fore.WHITE}5{Fore.LIGHTRED_EX}] {Fore.WHITE}Grabber By TLD (topsitessearch.com)
{Fore.LIGHTRED_EX}[{Fore.WHITE}6{Fore.LIGHTRED_EX}] {Fore.WHITE}Grabber Domain Random (www.topmillion.net)
{Fore.LIGHTRED_EX}[{Fore.WHITE}7{Fore.LIGHTRED_EX}] {Fore.WHITE}Grabber Popular Domains (Tranco)\n"""
    print(menus)
    try:
        choose = int(input(f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] {Fore.WHITE}Choose : "))
    except (EOFError, ValueError):
        print(f"{Fore.LIGHTRED_EX}Choose must be a number from 1 to 7.")
        return

    if choose == 1:
        CubDomain()
    elif choose == 2:
        try:
            keyword_file = SelectKeywordFile()
        except OSError as error:
            print(f"{Fore.LIGHTRED_EX}Unable to open file dialog: {error}")
            return
        if keyword_file is None:
            print(f"{Fore.LIGHTYELLOW_EX}No keyword file selected.")
            return

        try:
            with open(keyword_file, "r", encoding="utf-8") as keyword_handle:
                input_list = [line.strip() for line in keyword_handle if line.strip()]
        except OSError as error:
            print(f"{Fore.LIGHTRED_EX}Unable to read keyword file: {error}")
            return

        if not ConfigureProxyMode():
            return
        print(
            f"{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] "
            f"{Fore.WHITE}Loaded {Fore.LIGHTGREEN_EX}{len(input_list)} "
            f"{Fore.WHITE}keywords. Starting URLScan search..."
        )
        for index, keyword in enumerate(input_list, start=1):
            GrabberByKw(keyword, index, len(input_list))
    elif choose == 3:
        inp_tlds = ParseTlds(
            input(
                f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] "
                f"{Fore.WHITE}TLD Domain (ex: com,net,co,us) : "
            )
        )
        if not inp_tlds:
            print(f"{Fore.LIGHTRED_EX}At least one TLD is required.")
            return
        start_time = time.time()
        
        with ThreadPool(WORKER_COUNT) as pool:
            pool.map(GrabTldByTld, [(tld, "azstats") for tld in inp_tlds])
        
        end_time = time.time()

        print(f"{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Time Taken {Fore.LIGHTGREEN_EX}{str(end_time - start_time).split('.')[0]} {Fore.WHITE}Sec")
    elif choose == 4:
        inp_tlds = ParseTlds(
            input(
                f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] "
                f"{Fore.WHITE}TLD Domain (ex: com,net,co,us) : "
            )
        )
        if not inp_tlds:
            print(f"{Fore.LIGHTRED_EX}At least one TLD is required.")
            return
        start_time = time.time()
        
        with ThreadPool(WORKER_COUNT) as pool:
            pool.map(GrabTldByTld, [(tld, "pagesinventory") for tld in inp_tlds])
        
        end_time = time.time()

        print(f"\n{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Time Taken {Fore.LIGHTGREEN_EX}{str(end_time - start_time).split('.')[0]} {Fore.WHITE}Sec")
    elif choose == 5:
        inp_tlds = ParseTlds(
            input(
                f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] "
                f"{Fore.WHITE}TLD Domain (ex: com,net,co,us) : "
            )
        )
        if not inp_tlds:
            print(f"{Fore.LIGHTRED_EX}At least one TLD is required.")
            return
        try:
            inp_page = int(input(f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] {Fore.WHITE}Total Page (ex: 100) : "))
            if inp_page < 1:
                raise ValueError
        except ValueError:
            print(f"{Fore.LIGHTRED_EX}Total page must be a positive number.")
            return
        if inp_page > 1000:
            print(f"{Fore.LIGHTRED_EX}Total page cannot exceed 1000.")
            return
        list_url = []
        for inp_tld in inp_tlds:
            list_url.extend(GeneratePageTopSite(inp_tld, inp_page))
        
        start_time = time.time()
        
        with ThreadPool(min(DEFAULT_TOPSITE_WORKERS, WORKER_COUNT)) as pool:
            pool.map(GrabTopSite, list_url)
        
        end_time = time.time()

        print(f"\n{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Time Taken {Fore.LIGHTGREEN_EX}{str(end_time - start_time).split('.')[0]} {Fore.WHITE}Sec")
    elif choose == 6:
        list_url = getTopMillionPageUrl()
        
        start_time = time.time()
        
        with ThreadPool(WORKER_COUNT) as pool:
            pool.map(grabTopMillionPageUrl, list_url)
        
        end_time = time.time()

        print(f"\n{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Time Taken {Fore.LIGHTGREEN_EX}{str(end_time - start_time).split('.')[0]} {Fore.WHITE}Sec")
    elif choose == 7:
        try:
            raw_limit = input(
                f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] "
                f"{Fore.WHITE}Total domains (default {DEFAULT_TRANCO_LIMIT}, max {MAX_TRANCO_LIMIT}) : "
            ).strip()
            limit = int(raw_limit) if raw_limit else DEFAULT_TRANCO_LIMIT
        except ValueError:
            print(f"{Fore.LIGHTRED_EX}Domain limit must be a number.")
            return
        GrabTrancoDomains(limit)
    else:
        exit(f"{Fore.LIGHTRED_EX}[{Fore.WHITE}!{Fore.LIGHTRED_EX}] {Fore.LIGHTYELLOW_EX}Aborted.")
    PrintRunSummary(started_at)

def SelectKeywordFile():
    import tkinter as tk
    from tkinter import filedialog

    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise OSError(f"Tkinter file dialog unavailable: {error}") from error
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        return filedialog.askopenfilename(
            parent=root,
            title="Select keyword list",
            filetypes=[
                ("Text files", "*.txt"),
                ("All files", "*.*"),
            ],
        ) or None
    except tk.TclError as error:
        raise OSError(f"Tkinter file dialog unavailable: {error}") from error
    finally:
        try:
            root.attributes("-topmost", False)
            root.destroy()
        except tk.TclError:
            pass


def SelectProxyFile():
    import tkinter as tk
    from tkinter import filedialog

    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise OSError(f"Tkinter file dialog unavailable: {error}") from error
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        return filedialog.askopenfilename(
            parent=root,
            title="Select proxy list",
            filetypes=[
                ("Text files", "*.txt"),
                ("All files", "*.*"),
            ],
        ) or None
    except tk.TclError as error:
        raise OSError(f"Tkinter file dialog unavailable: {error}") from error
    finally:
        try:
            root.attributes("-topmost", False)
            root.destroy()
        except tk.TclError:
            pass


def ConfigureProxyMode():
    global PROXY_INDEX
    try:
        choice = input(
            f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] "
            f"{Fore.WHITE}Use proxy? (y/n): "
        ).strip().lower()
    except EOFError:
        print(f"{Fore.LIGHTYELLOW_EX}Proxy selection was cancelled.")
        return False
    if choice not in {"y", "yes"}:
        with PROXY_LOCK:
            PROXY_POOL.clear()
            PROXY_INDEX = 0
        print(f"{Fore.LIGHTGREEN_EX}Proxy disabled. Using direct connection.")
        return True

    try:
        proxy_file = SelectProxyFile()
    except OSError as error:
        print(f"{Fore.LIGHTRED_EX}Unable to open file dialog: {error}")
        return False
    if proxy_file is None:
        print(f"{Fore.LIGHTYELLOW_EX}No proxy file selected. Using direct connection.")
        return True
    try:
        count = ConfigureProxies(proxy_file)
    except (OSError, UnicodeError) as error:
        print(f"{Fore.LIGHTRED_EX}Unable to read proxy file: {error}")
        return False
    if not count:
        print(f"{Fore.LIGHTRED_EX}No valid proxy found in the selected file.")
        return False
    print(f"{Fore.LIGHTGREEN_EX}Loaded {count} proxies.")
    return True

def ParseTlds(value):
    parsed = []
    for value in value.split(","):
        tld = value.strip().lower().lstrip(".").rstrip(".")
        if not tld:
            continue
        normalized = NormalizeDomain(f"example.{tld}")
        if normalized and normalized.startswith("example."):
            parsed.append(normalized[len("example."):])
    return list(dict.fromkeys(parsed))

def getTopMillionPageUrl():
    try:
        req = RequestGet(
            "https://www.topmillion.net/pages/websites/",
            headers=REQUEST_HEADERS,
            timeout=REQUEST_TIMEOUT,
        )
        req.raise_for_status()

        pages = re.findall(r"/pages/websites/page/(\d+)/", req.text)
        if not pages:
            with STATS_LOCK:
                STATS["errors"] += 1
            sys.stdout.write(
                f"\n{Fore.LIGHTRED_EX}TopMillion did not return a page list."
            )
            return []

        last_page = max(map(int, pages))
        arr = []
        for page in range(1, last_page + 1):
            arr.append(f"https://www.topmillion.net/pages/websites/page/{page}/")
            
        return arr
    except requests.RequestException as error:
        with STATS_LOCK:
            STATS["errors"] += 1
        sys.stdout.write(f"\n{Fore.LIGHTRED_EX}TopMillion request failed: {error}")
        return []


def GetTrancoLatestList():
    response = RequestGet(
        "https://tranco-list.eu/api/lists/date/latest",
        headers=REQUEST_HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    metadata = response.json()
    if not metadata.get("available") or metadata.get("failed"):
        raise requests.RequestException("Tranco's latest list is not available")

    download_url = metadata.get("download", "")
    parsed_url = urlparse(download_url)
    path_parts = parsed_url.path.rstrip("/").split("/")
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "tranco-list.eu"
        or len(path_parts) < 4
        or path_parts[-1] != str(MAX_TRANCO_LIMIT)
    ):
        raise ValueError("Tranco returned an unexpected download URL")
    return metadata


def DownloadTrancoDomains(limit, metadata=None):
    if not 1 <= limit <= MAX_TRANCO_LIMIT:
        raise ValueError(f"Domain limit must be between 1 and {MAX_TRANCO_LIMIT}")
    metadata = metadata or GetTrancoLatestList()
    download_url = metadata.get("download", "").rstrip("/")
    download_base = download_url.rsplit("/", 1)[0]

    response = RequestGet(
        f"{download_base}/{limit}",
        headers=REQUEST_HEADERS,
        timeout=max(30, REQUEST_TIMEOUT),
    )
    response.raise_for_status()
    domains = []
    for row in csv.reader(StringIO(response.text)):
        if len(row) < 2:
            continue
        domain = NormalizeDomain(row[1])
        if domain:
            domains.append(domain)
        if len(domains) >= limit:
            break
    return domains


def GrabTrancoDomains(limit=DEFAULT_TRANCO_LIMIT, metadata=None):
    try:
        if not 1 <= limit <= MAX_TRANCO_LIMIT:
            raise ValueError(f"Domain limit must be between 1 and {MAX_TRANCO_LIMIT}")
        metadata = metadata or GetTrancoLatestList()
        domains = DownloadTrancoDomains(limit, metadata)
        list_id = metadata.get("list_id", "latest")
        saved = AppendUniqueDomains(
            ResultPath("Tranco-Domain.txt"),
            domains,
            "Tranco",
            f"list={list_id}; top={limit}",
        )
        print(
            f"Tranco list {list_id}: {saved} new domains from the top {limit} "
            f"({len(domains)} valid entries)."
        )
        return True, list_id
    except (requests.RequestException, ValueError, KeyError) as error:
        with STATS_LOCK:
            STATS["errors"] += 1
        print(f"{Fore.LIGHTRED_EX}Tranco request failed: {error}")
        return False, None


def grabTopMillionPageUrl(url):
    try:
        page = url.split("/")[-2]
        req = RequestGet(url, headers=REQUEST_HEADERS, timeout=REQUEST_TIMEOUT)
        req.raise_for_status()

        domains = [
            j.replace("https://", "").replace("http://", "").split("?")[0]
            for j in re.findall(
                r"https?://s\.wordpress\.com/mshots/v1/([^\"'<]+)\?w=400",
                req.text,
            )
        ]
        
        if len(domains) != 0:
            saved = AppendUniqueDomains(ResultPath("Random-Domain.txt"), domains, "TopMillion", url)
            sys.stdout.write(f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}{saved} {Fore.WHITE}New Domains From Page {page}!")
        else:
            sys.stdout.write(f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}0 {Fore.WHITE}Domain Grabbed From Page {page}!")
        return True
    except requests.RequestException as error:
        sys.stdout.write(
            f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}0 {Fore.WHITE}"
            f"Domain Grabbed From Page {page} ({error})!"
        )
        with STATS_LOCK:
            STATS["errors"] += 1
        return False

def GrabTopSite(url):
    try:
        page = url.rstrip("/").split("/")[-1]
        response = None
        last_error = None
        for attempt in range(2):
            try:
                response = RequestGet(
                    url,
                    headers=REQUEST_HEADERS,
                    timeout=REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                break
            except requests.RequestException as error:
                last_error = error
                if attempt == 0:
                    time.sleep(1)

        if response is None:
            raise last_error

        domains = re.findall(
            r'(?:domain=|/(?:domain|site)/|domains/)([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,})',
            response.text,
            flags=re.IGNORECASE,
        )
        domains = [
            domain.lower().rstrip(".")
            for domain in dict.fromkeys(domains)
            if "." in domain
        ]
        
        if len(domains) == 0:
            sys.stdout.write(
                f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}0 {Fore.WHITE}"
                f"Domain Grabbed From Page {page} (no matching domain links)!"
            )
        else:
            saved = AppendUniqueDomains(ResultPath("grab_tld.txt"), domains, "topsitessearch.com", url)
            sys.stdout.write(f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}{saved} {Fore.WHITE}New Domains From Page {page}!")
        return True
    except requests.RequestException as error:
        status = getattr(error.response, "status_code", None)
        reason = f"HTTP {status}" if status else str(error)
        sys.stdout.write(
            f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}0 {Fore.WHITE}"
            f"Domain Grabbed From Page {page} ({reason})!"
        )
        with STATS_LOCK:
            STATS["errors"] += 1
        return False

def GeneratePageTopSite(tld, totalPage):
    return [
        f"https://www.topsitessearch.com/domains/.{tld}/{page}"
        for page in range(1, totalPage + 1)
    ]

def CubDomain_GetDomain(urls: str):
    try:
        response = RequestGet(urls, headers=REQUEST_HEADERS, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        req = response.text

        all_domains = re.findall(
            r'<a[^>]+href=["\'](?:https?://www\.cubdomain\.com)?/site/([^"\'>/?]+)'
            r'|<div[^>]+class=["\'][^"\']*\bcol-md-4\b[^"\']*["\'][^>]*>'
            r'\s*<a[^>]*>([^<]+)',
            req,
            flags=re.IGNORECASE,
        )
        all_domains = [
            (domain[0] or domain[1]).strip()
            for domain in all_domains
            if (domain[0] or domain[1]).strip()
        ]
        
        if len(all_domains) == 0:
            sys.stdout.write(
                f"\n{Fore.LIGHTCYAN_EX}[{Fore.LIGHTBLUE_EX}-{Fore.LIGHTCYAN_EX}] "
                f"{Fore.WHITE}No domain data in page (source returned app shell)"
            )
        else:
            sys.stdout.write(f"\n{Fore.LIGHTCYAN_EX}[{Fore.LIGHTBLUE_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Grabbed {Fore.LIGHTGREEN_EX}{len(all_domains)} {Fore.WHITE}Domain")
            AppendUniqueDomains(ResultPath("cubdomain_bydate.txt"), all_domains, "CubDomain", urls)
    except requests.RequestException as error:
        with STATS_LOCK:
            STATS["errors"] += 1
        sys.stdout.write(f"\n{Fore.LIGHTRED_EX}CubDomain request failed: {error}")

def CubDomain_GetAllPages(date: str):
    global all_pages_link
    
    try:
        response = RequestGet(
            f"https://www.cubdomain.com/domains-registered-by-date/{date}/1",
            headers=REQUEST_HEADERS,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        all_pages_link.append(response.url)
        all_pages = re.findall(
            r'<a[^>]+class=["\']?page-link["\']?[^>]+href=["\']([^"\']+)',
            response.text,
            flags=re.IGNORECASE,
        )
        for page_url in all_pages:
            all_pages_link.append(urljoin(response.url, page_url))
    except requests.RequestException as error:
        with STATS_LOCK:
            STATS["errors"] += 1
        sys.stdout.write(f"\n{Fore.LIGHTRED_EX}CubDomain page request failed: {error}")

def SaveTldDomains(domains, source="TLD search", query=""):
    return AppendUniqueDomains(ResultPath("grab_tld.txt"), domains, source, query)

def FetchCertificateDomains(tld):
    last_error = None
    for attempt in range(2):
        try:
            response = RequestGet(
                "https://crt.sh/",
                params={"q": f".{tld}", "output": "json"},
                headers=REQUEST_HEADERS,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            records = response.json()
            domains = []
            for record in records:
                for name in record.get("name_value", "").splitlines():
                    name = name.strip().lower().lstrip("*.")
                    if name.endswith(f".{tld}") and " " not in name:
                        domains.append(name)
            return domains
        except (requests.RequestException, ValueError) as error:
            last_error = error
            if attempt == 0:
                time.sleep(2)

    raise requests.RequestException(
        f"Certificate Transparency service unavailable after 2 attempts: {last_error}"
    )

def FetchKeywordDomains(keyword):
    last_error = None
    search_terms = [
        term.lower()
        for term in re.findall(r"[a-z0-9-]+", keyword.lower())
        if len(term) >= 3
    ]
    if not search_terms:
        return []

    for attempt in range(2):
        try:
            response = RequestGet(
                "https://crt.sh/",
                params={"q": f"%{keyword}%", "output": "json"},
                headers=REQUEST_HEADERS,
                timeout=KEYWORD_TIMEOUT,
            )
            response.raise_for_status()
            records = response.json()
            domains = []
            for record in records:
                for name in record.get("name_value", "").splitlines():
                    name = name.strip().lower().lstrip("*.")
                    if "." in name and any(term in name for term in search_terms):
                        domains.append(name)
            return domains
        except (requests.RequestException, ValueError) as error:
            last_error = error
            if attempt == 0:
                time.sleep(2)

    raise requests.RequestException(
        f"Keyword fallback unavailable after 2 attempts: {last_error}"
    )

def FetchUrlscanKeywordDomains(keyword):
    terms = list(dict.fromkeys(
        term for term in re.findall(r"[a-z0-9-]+", keyword.lower())
        if len(term) >= 3
    ))
    if not terms:
        return []

    query = " OR ".join(
        f"page.domain:{term} OR page.url:{term}" for term in terms
    )
    last_error = None
    for attempt in range(MAX_URLSCAN_RATE_LIMIT_RETRIES + 1):
        try:
            response = RequestGet(
                "https://urlscan.io/api/v1/search/",
                params={"q": query},
                headers=REQUEST_HEADERS,
                timeout=KEYWORD_TIMEOUT,
            )
            response.raise_for_status()
            domains = []
            for result in response.json().get("results", []):
                domain = result.get("page", {}).get("domain", "")
                if domain and "." in domain:
                    domains.append(domain.lower().strip())
            return list(dict.fromkeys(domains))
        except (requests.RequestException, ValueError) as error:
            last_error = error
            status = getattr(getattr(error, "response", None), "status_code", None)
            if status == 429:
                retry_after = getattr(
                    getattr(error, "response", None), "headers", {}
                ).get("Retry-After", "")
                retry_seconds = ParseRetryAfter(
                    retry_after, default=5 * (attempt + 1)
                )
                if attempt < MAX_URLSCAN_RATE_LIMIT_RETRIES:
                    WriteOutput(
                        f"URLScan rate limit for {keyword!r}; retrying in "
                        f"{retry_seconds}s ({attempt + 1}/"
                        f"{MAX_URLSCAN_RATE_LIMIT_RETRIES})"
                    )
                    time.sleep(retry_seconds)
                    continue
                raise UrlscanRateLimitError(
                    "URLScan rate limit retry limit reached",
                    retry_after=retry_seconds,
                ) from error
            if attempt < MAX_URLSCAN_RATE_LIMIT_RETRIES:
                retry_after = getattr(getattr(error, "response", None), "headers", {}).get(
                    "Retry-After", ""
                )
                if status != 429:
                    time.sleep(2)

    raise requests.RequestException(
        f"URLScan search unavailable after 4 attempts: {last_error}"
    )

def FetchKeywordFallbacks(keyword):
    domains = FetchUrlscanKeywordDomains(keyword)
    if not domains:
        domains = FetchKeywordDomains(keyword)
        source = "crt.sh"
    else:
        source = "URLScan"
    return list(dict.fromkeys(domains)), source

def GrabTldByTld(task):
    tld, source = task
    source_url = (
        f"https://azstats.org/top/domain-zone/{tld}/1"
        if source == "azstats"
        else f"https://www.pagesinventory.com/tld/{tld}/a.html"
    )
    page = f"{source}:{tld}"

    source_error = None
    try:
        response = RequestGet(source_url, headers=REQUEST_HEADERS, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        domains = re.findall(
            r'(?:href=["\'](?:https?://[^"\']+)?/(?:site|domain)/|domain=)'
            r'([^"\'&<>\s/?]+)',
            response.text,
            flags=re.IGNORECASE,
        )
        if domains:
            saved = SaveTldDomains(domains, source, tld)
            sys.stdout.write(
                f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}{saved} "
                f"{Fore.WHITE}Grabbed From {page}!"
            )
            return True
    except requests.RequestException as error:
        source_error = error

    try:
        domains = FetchCertificateDomains(tld)
        saved = SaveTldDomains(domains, "crt.sh", tld)
        sys.stdout.write(
            f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}{saved} "
            f"{Fore.WHITE}Grabbed From public fallback {tld}!"
        )
        return True
    except requests.RequestException as error:
        sys.stdout.write(
            f"\n{Fore.WHITE}---> {Fore.LIGHTBLUE_EX}0 {Fore.WHITE}Domain "
            f"Grabbed From {page}: source unavailable ({source_error}); "
            f"fallback unavailable ({error})."
        )
        with STATS_LOCK:
            STATS["errors"] += 1
        return False

def daterange(start_date, end_date):
    for n in range(int((end_date - start_date).days) + 1):
        yield start_date + timedelta(n)

def CubDomain():
    try:
        from_date = input(
            f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] "
            f"{Fore.WHITE}From Date (ex: YYYY-mm-dd) : "
        )
        to_date = input(
            f"{Fore.LIGHTRED_EX}[{Fore.WHITE}?{Fore.LIGHTRED_EX}] "
            f"{Fore.WHITE}To Date (ex: YYYY-mm-dd) : "
        )
    except EOFError:
        print(f"{Fore.LIGHTRED_EX}Date input was cancelled.")
        return
    CubDomainForRange(from_date, to_date)


def CubDomainForRange(from_date, to_date, workers=None):
    global all_pages_link
    try:
        date1 = datetime.strptime(from_date, "%Y-%m-%d")
        date2 = datetime.strptime(to_date, "%Y-%m-%d")
    except (TypeError, ValueError):
        print(f"{Fore.LIGHTRED_EX}Date must use the YYYY-mm-dd format.")
        return False

    if date1 > date2:
        print(f"{Fore.LIGHTRED_EX}From Date cannot be later than To Date.")
        return False

    days = (date2 - date1).days + 1
    if days > MAX_DATE_RANGE_DAYS:
        print(
            f"{Fore.LIGHTRED_EX}Date range is {days} days; configured maximum is "
            f"{MAX_DATE_RANGE_DAYS}. Adjust max_date_range_days in config to proceed."
        )
        return False

    all_pages_link.clear()
    date_arr = [ f"{str(this_date.year)}-{str(this_date.month).zfill(2)}-{str(this_date.day).zfill(2)}" for this_date in daterange(date1, date2) ]

    print(f"{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Grabbing All Pages")

    start_time = time.time()

    with ThreadPool(workers or WORKER_COUNT) as pool:
        pool.map(CubDomain_GetAllPages, date_arr)

    print(f"{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Grabbing Domain From {Fore.LIGHTGREEN_EX}{len(all_pages_link)} {Fore.WHITE}Pages")

    all_pages_link = list(dict.fromkeys(all_pages_link))
    with ThreadPool(workers or WORKER_COUNT) as pools:
        pools.map(CubDomain_GetDomain, all_pages_link)

    end_time = time.time()

    result_file = ResultPath("cubdomain_bydate.txt")
    domain_count = 0
    if os.path.exists(result_file):
        with open(result_file, "r", encoding="utf-8") as result_handle:
            domain_count = sum(1 for line in result_handle if line.strip())

    print(f"\n\n{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Done Grabbing {Fore.LIGHTGREEN_EX}{domain_count} {Fore.WHITE}Domain")
    print(f"{Fore.LIGHTCYAN_EX}[{Fore.LIGHTGREEN_EX}-{Fore.LIGHTCYAN_EX}] {Fore.WHITE}Time Taken {Fore.LIGHTGREEN_EX}{str(end_time - start_time).split('.')[0]} {Fore.WHITE}Sec")
    return True

def GrabberByKw(kw, index=1, total=1):
    print(
        f"\n[{index}/{total}] Searching keyword "
        f"{Fore.LIGHTBLUE_EX}{kw}{Fore.WHITE} via URLScan...",
        end="",
        flush=True,
    )
    try:
        fallback_domains, source = FetchKeywordFallbacks(kw)
        saved = SaveKeywordDomains(fallback_domains, kw, source)
        sys.stdout.write(
            f" {Fore.WHITE}-- got {Fore.LIGHTGREEN_EX}{saved} "
            f"{Fore.WHITE}Domain"
        )
    except UrlscanRateLimitError as error:
        sys.stdout.write(
            f" {Fore.WHITE}-- {Fore.LIGHTRED_EX}{error}"
        )
        with STATS_LOCK:
            STATS["errors"] += 1
        return False
    except requests.RequestException as error:
        sys.stdout.write(
            f" {Fore.WHITE}-- {Fore.LIGHTRED_EX}No result ({error})"
        )
        with STATS_LOCK:
            STATS["errors"] += 1
        return False
    return True

def SaveKeywordDomains(domains, keyword="", source="URLScan"):
    return AppendUniqueDomains(ResultPath("domain_keyword.txt"), domains, source, keyword)


def BuildArgumentParser():
    parser = argparse.ArgumentParser(
        description="Collect public domain data from supported sources."
    )
    parser.add_argument(
        "--mode",
        choices=("keyword", "tld", "date", "random", "tranco", "export"),
        help="Run a job without the interactive menu.",
    )
    parser.add_argument("--input", help="Keyword text file, one keyword per line.")
    parser.add_argument("--tld", help="Comma separated TLDs, such as com,net.")
    parser.add_argument("--source", choices=("azstats", "pagesinventory", "topsitessearch"))
    parser.add_argument("--pages", type=int, default=1, help="Pages per TLD for topsitessearch (maximum 1000).")
    parser.add_argument("--limit", type=int, default=DEFAULT_TRANCO_LIMIT, help=f"Number of Tranco domains to download (1-{MAX_TRANCO_LIMIT}).")
    parser.add_argument("--from", dest="from_date", help="Start date (YYYY-MM-DD).")
    parser.add_argument("--to", dest="to_date", help="End date (YYYY-MM-DD).")
    parser.add_argument("--proxy", help="Proxy list file, one proxy URL per line.")
    parser.add_argument("--config", help="Optional JSON configuration file.")
    parser.add_argument("--output-dir", help="Directory for result and checkpoint files.")
    parser.add_argument("--workers", type=int, help=f"Concurrent workers (1-{MAX_WORKERS}).")
    parser.add_argument("--timeout", type=int, help="HTTP request timeout in seconds.")
    parser.add_argument("--max-date-range-days", type=int, help="Maximum allowed date range.")
    parser.add_argument("--exclude-file", help="Text file of domains to omit from results.")
    parser.add_argument("--min-domain-length", type=int, help="Minimum hostname length to save/export.")
    parser.add_argument("--filter-tld", help="Only save/export these comma-separated TLDs.")
    parser.add_argument("--resume", action="store_true", help="Resume from the saved checkpoint.")
    parser.add_argument("--checkpoint", help="Checkpoint JSON path; defaults to output-dir/checkpoint.json.")
    parser.add_argument("--format", dest="output_format", choices=("txt", "csv", "json"), default="txt")
    parser.add_argument("--export-path", help="Optional CSV/JSON export path.")
    return parser


def RunCheckpointedPool(tasks, task_key, worker, checkpoint_path, completed, workers):
    pending = [task for task in tasks if task_key(task) not in completed]
    if not pending:
        WriteOutput("All matching tasks are already present in the checkpoint.")
        return

    def process(task):
        key = task_key(task)
        succeeded = worker(task)
        if succeeded:
            MarkCheckpoint(checkpoint_path, completed, key)
            with STATS_LOCK:
                STATS["completed"] += 1
        return succeeded

    with ThreadPool(workers) as pool:
        pool.map(process, pending)


def RunCli(args):
    config = LoadConfig(args.config)
    overrides = {}
    if args.output_dir:
        overrides["output_dir"] = args.output_dir
    if args.workers is not None:
        overrides["workers"] = args.workers
    if args.timeout is not None:
        overrides["request_timeout"] = args.timeout
    if args.max_date_range_days is not None:
        overrides["max_date_range_days"] = args.max_date_range_days
    if args.min_domain_length is not None:
        overrides["min_domain_length"] = args.min_domain_length
    if args.filter_tld:
        parsed_filter_tlds = ParseTlds(args.filter_tld)
        if not parsed_filter_tlds:
            raise ValueError("--filter-tld must include at least one valid TLD")
        overrides["filter_tlds"] = parsed_filter_tlds
    ConfigureRuntime({**config, **overrides})

    if args.exclude_file:
        with open(args.exclude_file, "r", encoding="utf-8") as exclude_handle:
            EXCLUDED_DOMAINS.update(
                domain for line in exclude_handle
                if (domain := NormalizeDomain(line))
            )
    if args.mode == "export":
        if args.output_format == "txt":
            raise ValueError("Export mode requires --format csv or --format json")
        count, path = ExportResults(args.output_format, args.export_path)
        print(f"Exported {count} domains to {path}")
        return 0

    proxy_path = args.proxy or config.get("proxy_file")
    if proxy_path:
        proxy_count = ConfigureProxies(proxy_path)
        if not proxy_count:
            raise ValueError("No valid proxy found in the proxy file")

    checkpoint_path = args.checkpoint or ResultPath("checkpoint.json")
    completed = LoadCheckpoint(checkpoint_path) if args.resume else set()
    started_at = time.time()

    if args.mode == "keyword":
        if not args.input:
            raise ValueError("Keyword mode requires --input")
        with open(args.input, "r", encoding="utf-8") as keyword_handle:
            keywords = list(dict.fromkeys(line.strip() for line in keyword_handle if line.strip()))
        for index, keyword in enumerate(keywords, start=1):
            key = f"keyword:{keyword}"
            if args.resume and key in completed:
                continue
            if GrabberByKw(keyword, index, len(keywords)):
                MarkCheckpoint(checkpoint_path if args.resume else None, completed, key)
                with STATS_LOCK:
                    STATS["completed"] += 1
    elif args.mode == "tld":
        if not args.tld:
            raise ValueError("TLD mode requires --tld")
        tlds = ParseTlds(args.tld)
        if not tlds:
            raise ValueError("No valid TLD was provided")
        source = args.source or config.get("source", "azstats")
        if source == "topsitessearch":
            if args.pages < 1 or args.pages > 1000:
                raise ValueError("--pages must be between 1 and 1000")
            tasks = [url for tld in tlds for url in GeneratePageTopSite(tld, args.pages)]
            RunCheckpointedPool(
                tasks,
                lambda url: f"topsites:{url}",
                GrabTopSite,
                checkpoint_path if args.resume else None,
                completed,
                min(DEFAULT_TOPSITE_WORKERS, WORKER_COUNT),
            )
        else:
            if source not in {"azstats", "pagesinventory"}:
                raise ValueError("TLD source must be azstats, pagesinventory, or topsitessearch")
            tasks = [(tld, source) for tld in tlds]
            RunCheckpointedPool(
                tasks,
                lambda task: f"tld:{task[1]}:{task[0]}",
                GrabTldByTld,
                checkpoint_path if args.resume else None,
                completed,
                WORKER_COUNT,
            )
    elif args.mode == "date":
        if not args.from_date or not args.to_date:
            raise ValueError("Date mode requires --from and --to")
        if not CubDomainForRange(args.from_date, args.to_date):
            return 1
        with STATS_LOCK:
            STATS["completed"] += 1
    elif args.mode == "random":
        pages = getTopMillionPageUrl()
        RunCheckpointedPool(
            pages,
            lambda url: f"topmillion:{url}",
            grabTopMillionPageUrl,
            checkpoint_path if args.resume else None,
            completed,
            WORKER_COUNT,
        )
    elif args.mode == "tranco":
        if not 1 <= args.limit <= MAX_TRANCO_LIMIT:
            raise ValueError(f"--limit must be between 1 and {MAX_TRANCO_LIMIT}")
        metadata = GetTrancoLatestList()
        checkpoint_key = f"tranco:{metadata.get('list_id')}:{args.limit}"
        if args.resume and checkpoint_key in completed:
            print(f"Tranco list {metadata.get('list_id')} already completed for this limit.")
        else:
            succeeded, _ = GrabTrancoDomains(args.limit, metadata)
            if succeeded:
                MarkCheckpoint(checkpoint_path if args.resume else None, completed, checkpoint_key)
                with STATS_LOCK:
                    STATS["completed"] += 1
    else:
        raise ValueError("Choose a mode from keyword, tld, date, random, tranco, export")

    elapsed = time.time() - started_at
    print(
        f"\nSummary: {STATS['completed']} tasks completed, "
        f"{STATS['new_domains']} new domains, {STATS['duplicates']} duplicates, "
        f"{STATS['errors']} errors in {elapsed:.1f}s"
    )
    if args.output_format in {"csv", "json"}:
        count, path = ExportResults(args.output_format, args.export_path)
        print(f"Exported {count} domains to {path}")
    return 0 if STATS["errors"] == 0 else 1


if __name__ == "__main__":
    InstallThreadSafeStdout()
    cli_args = BuildArgumentParser().parse_args()
    try:
        if cli_args.mode:
            raise SystemExit(RunCli(cli_args))
        Menu()
    except (OSError, TypeError, ValueError, requests.RequestException) as error:
        print(f"{Fore.LIGHTRED_EX}Error: {error}")
        raise SystemExit(2)
