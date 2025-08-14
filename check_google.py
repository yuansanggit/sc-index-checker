# check_google.py — 抗超时 & 自动识别URL列版
import csv, time, random
from pathlib import Path

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
import httplib2
from google_auth_httplib2 import AuthorizedHttp

# 你的 Search Console 属性（你用的是域属性，保持这样即可）
GSC_PROPERTY = "https://wegic.ai/"

INPUT_FILE = "urls.csv"
OUTPUT_FILE = "results.csv"
SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]

def get_service():
    creds = None
    token_path = Path("token.json")
    client_secret_path = Path("client_secret.json")

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not client_secret_path.exists():
                raise FileNotFoundError("缺少 client_secret.json，请放到本目录并命名为 client_secret.json")
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_path), SCOPES)
            # 本地回调（加 host，避免端口解析问题）
            creds = flow.run_local_server(port=0, host="127.0.0.1")
        token_path.write_text(creds.to_json(), encoding="utf-8")

    # 给 HTTP 客户端设置超时（秒），并使用授权 HTTP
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
    candidates = ["url", "链接", "link"]
    for i, name in enumerate(header):
        n = (name or "").strip().lower()
        if any(c in n for c in candidates): return i
    return 0

def load_urls(path):
    urls = []
    with open(path, "r", encoding="utf-8") as f:
        reader, header, dialect = detect_reader(f)
        idx = url_col_index(header)
        print(f"已识别分隔符：{repr(dialect.delimiter)}，URL 列索引：{idx}")
        # 如果第一行其实是数据行
        if header and (header[idx] or "").strip().lower().startswith("http"):
            urls.append(header[idx].strip().strip('"').strip("'"))
        for row in reader:
            if not row or idx >= len(row): continue
            u = (row[idx] or "").strip().strip('"').strip("'")
            if not u: continue
            if not (u.startswith("http://") or u.startswith("https://")): continue
            urls.append(u)
    return urls

def inspect_once(service, url):
    body = {"inspectionUrl": url, "siteUrl": GSC_PROPERTY, "languageCode": "zh-CN"}
    return service.urlInspection().index().inspect(body=body).execute(num_retries=0)

def inspect_url_with_retry(service, url):
    # 最多 5 次：1s → 2s → 4s → 8s → 10s（带少许随机抖动）
    backoffs = [1, 2, 4, 8, 10]
    last_err = ""
    for i, b in enumerate(backoffs, 1):
        try:
            res = inspect_once(service, url)
            idx = res.get("inspectionResult", {}).get("indexStatusResult", {})
            return {
                "status": "已收录" if idx.get("indexed", False) else "未收录",
                "coverage": idx.get("coverageState", ""),
                "verdict": idx.get("verdict", ""),
                "last_crawl": idx.get("lastCrawlTime", ""),
                "robots": idx.get("robotsTxtState", ""),
                "fetch": idx.get("pageFetchState", ""),
                "raw": ""
            }
        except Exception as e:
            last_err = str(e)
            transient = any(key in last_err.lower() for key in [
                "timed out", "timeout", "deadline", "connection aborted",
                "temporarily unavailable", "reset by peer", "unreachable"
            ])
            if not transient and i >= 2:
                break
            time.sleep(b + random.uniform(0, 0.5))
    return {"status": "查询失败", "coverage": "", "verdict": "", "last_crawl": "", "robots": "", "fetch": "", "raw": last_err}

def main():
    service = get_service()
    urls = load_urls(INPUT_FILE)
    print(f"共读取 {len(urls)} 条 URL，将开始检测 ...")

    with open(OUTPUT_FILE, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["url", "状态", "coverage", "verdict", "last_crawl", "robots", "fetch", "备注/错误"])
        for i, url in enumerate(urls, 1):
            result = inspect_url_with_retry(service, url)
            writer.writerow([url, result["状态" if False else "status"], result["coverage"], result["verdict"], result["last_crawl"], result["robots"], result["fetch"], result["raw"]])
            # 为了防配额，温和限速
            time.sleep(1.0)

    print(f"完成。结果已写入 {OUTPUT_FILE}")

if __name__ == "__main__":
    main()

