# check_google.py — GitHub Actions friendly, URL-prefix: https://wegic.ai/
# - Reads urls.csv (any common delimiter)
# - Uses token.json (from GitHub Secrets) to auth and refresh
# - Robust timeout + retries
# - Status is inferred from coverage (supports Chinese/English)

import csv, time, random, json
from pathlib import Path

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
import httplib2
from google_auth_httplib2 import AuthorizedHttp

# >>> IMPORTANT: this matches your Search Console property (URL-prefix) <<<
GSC_PROPERTY = "https://wegic.ai/"

INPUT_FILE = "urls.csv"
OUTPUT_FILE = "results.csv"
SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]

def get_service(creds=None):
    """
    Build Search Console service with timeout.
    On Actions we refresh from token.json. If refresh fails, falls back to local OAuth (for local runs).
    """
    if creds is None:
        token_path = Path("token.json")
        if token_path.exists():
            token_text = token_path.read_text(encoding="utf-8")
            token_data = json.loads(token_text) if token_text else None
            if token_data:
                creds = Credentials.from_authorized_user_info(token_data, SCOPES)
        else:
            raise FileNotFoundError("token.json is missing. Put your token.json here via GitHub Secrets.")

    if not creds.valid:
        try:
            creds.refresh(Request())
            Path("token.json").write_text(creds.to_json(), encoding="utf-8")
        except Exception:
            # Local fallback only (not used on Actions)
            flow = InstalledAppFlow.from_client_secrets_file("client_secret.json", SCOPES)
            creds = flow.run_local_server(port=0, host="127.0.0.1")
            Path("token.json").write_text(creds.to_json(), encoding="utf-8")

    http = httplib2.Http(timeout=30)
    authed_http = AuthorizedHttp(creds, http=http)
    return build("searchconsole", "v1", http=authed_http, cache_discovery=False)

def detect_reader(fobj):
    sample = fobj.read(4096); fobj.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=[',','\t',';','|'])
    except csv.Error:
        class D(csv.excel):
            delimiter = '\t' if '\t' in sample else ','
        dialect = D()
    reader = csv.reader(fobj, dialect)
    header = next(reader, [])
    return reader, header, dialect

def url_col_index(header):
    if not header: return 0
    candidates = ["url","link","链接"]
    for i, name in enumerate(header):
        if any(c in (name or "").strip().lower() for c in candidates):
            return i
    return 0

def load_urls(path):
    urls = []
    with open(path, "r", encoding="utf-8") as f:
        reader, header, dialect = detect_reader(f)
        idx = url_col_index(header)
        print(f"Detected delimiter: {repr(dialect.delimiter)} | URL column index: {idx}")
        # header might actually be data
        if header and (header[idx] or "").strip().lower().startswith(("http://","https://")):
            urls.append(header[idx].strip().strip('"').strip("'"))
        for row in reader:
            if not row or idx >= len(row): continue
            u = (row[idx] or "").strip().strip('"').strip("'")
            if not u or not u.lower().startswith(("http://","https://")): continue
            urls.append(u)
    return urls

def inspect_once(service, url):
    body = {"inspectionUrl": url, "siteUrl": GSC_PROPERTY, "languageCode": "zh-CN"}
    # our own retries below; keep num_retries=0 here
    return service.urlInspection().index().inspect(body=body).execute(num_retries=0)

def infer_index_status_cn_en(coverage_text: str) -> str:
    """
    Return '已收录' or '未收录' based on coverage (supports CN/EN).
    Negative-first to avoid 'not indexed' containing 'indexed'.
    """
    s = str(coverage_text or "")
    sl = s.lower()

    # clear negatives first
    if ("未编入索引" in s) or ("not indexed" in sl):
        return "未收录"

    # explicit negatives by meaning
    if any(k in s for k in ["软 404", "网页会自动重定向", "无法识别", "重定向"]):
        return "未收录"

    # positives
    if ("编入索引" in s and "未编入索引" not in s) or ("indexed" in sl):
        return "已收录"

    # fallback conservative
    return "未收录"

def inspect_with_retry(service, url):
    backoffs = [1, 2, 4, 8, 10]
    last_err = ""
    for attempt, b in enumerate(backoffs, 1):
        try:
            res = inspect_once(service, url)
            idx = res.get("inspectionResult", {}).get("indexStatusResult", {})
            coverage = idx.get("coverageState", "")
            status = infer_index_status_cn_en(coverage)
            return {
                "status": status,  # '已收录' or '未收录'
                "coverage": coverage,
                "verdict": idx.get("verdict", ""),
                "last_crawl": idx.get("lastCrawlTime", ""),
                "robots": idx.get("robotsTxtState", ""),
                "fetch": idx.get("pageFetchState", ""),
                "error": ""
            }
        except Exception as e:
            last_err = str(e)
            transient = any(k in last_err.lower() for k in [
                "timed out","timeout","deadline","connection aborted",
                "temporarily unavailable","reset by peer","unreachable"
            ])
            if not transient and attempt >= 2:
                break
            time.sleep(b + random.uniform(0, 0.5))
    return {"status": "查询失败", "coverage": "", "verdict": "", "last_crawl": "", "robots": "", "fetch": "", "error": last_err}

def main():
    # On Actions: read token.json and refresh
    token_path = Path("token.json")
    if not token_path.exists():
        raise FileNotFoundError("token.json not found. Add it via GitHub Secrets (TOKEN_JSON).")
    token_text = token_path.read_text(encoding="utf-8")
    token_data = json.loads(token_text) if token_text else None
    creds = Credentials.from_authorized_user_info(token_data, SCOPES) if token_data else None

    service = get_service(creds)
    urls = load_urls(INPUT_FILE)
    print(f"Total URLs: {len(urls)}. Starting checks...")

    ok = 0; fail = 0
    with open(OUTPUT_FILE, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        # Chinese headers to match your past exports
        w.writerow(["url","状态","coverage","verdict","last_crawl","robots","fetch","备注/错误"])
        for i, url in enumerate(urls, 1):
            r = inspect_with_retry(service, url)
            w.writerow([url, r["status"], r["coverage"], r["verdict"], r["last_crawl"], r["robots"], r["fetch"], r["error"]])
            ok += (r["status"] != "查询失败"); fail += (r["status"] == "查询失败")
            print(f"[{i}/{len(urls)}] {url} -> {r['status']} ({r['coverage']}/{r['verdict']})")
            time.sleep(1.0)

    print(f"Done. succeed={ok}, failed={fail}. Results written to {OUTPUT_FILE}")

if __name__ == "__main__":
    main()
