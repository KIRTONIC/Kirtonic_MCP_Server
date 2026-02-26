from fastapi import FastAPI, Request
from pydantic import BaseModel, HttpUrl
import requests, re, boto3, json
from web_extractor import extract_relevant_text

app = FastAPI()

# ==== TEST ENV: Serper.dev API Key (us-east-1) ====
SECRET_NAME = "serper-api-key"
REGION_NAME = "eu-west-2"

def get_secret(secret_name, region_name):
    """Load a secret string (or JSON) from AWS Secrets Manager."""
    session = boto3.session.Session()
    client = session.client(service_name="secretsmanager", region_name=region_name)
    get_secret_value_response = client.get_secret_value(SecretId=secret_name)
    secret = get_secret_value_response["SecretString"]
    try:
        return json.loads(secret)
    except Exception:
        return secret  # not JSON, return as string

try:
    secret = get_secret(SECRET_NAME, REGION_NAME)
    if isinstance(secret, dict):
        SERPER_API_KEY = secret.get("SERPER_API_KEY") or secret.get("serper-api-key") or list(secret.values())[0]
    else:
        SERPER_API_KEY = secret
    print("Loaded SERPER_API_KEY (first 5 chars):", SERPER_API_KEY[:5] + "*****")
except Exception as e:
    print("ERROR: Could not load SERPER_API_KEY:", str(e))
    SERPER_API_KEY = None

NUM_PAGES_TO_SCRAPE = 1

def format_as_list(text: str) -> str:
    """Normalize bullet-like lines into Markdown dashes for consistent rendering."""
    lines = text.splitlines()
    formatted = []
    for line in lines:
        if re.match(r"^\s*[\-\*\•\·\d]+\s", line):
            item = re.sub(r"^\s*[\-\*\•\·\d]+\s*", "- ", line)
            formatted.append(item)
        else:
            formatted.append(line)
    return "\n".join(formatted)

@app.get("/health")
async def health():
    """Simple health check endpoint."""
    return {"status": "ok", "region": REGION_NAME}

# ===== URL → Clean Text (no storage here) =====
class ExtractPayload(BaseModel):
    url: HttpUrl
    prompt: str | None = None
    max_chars: int = 20000

@app.post("/extract")
async def extract_url(payload: ExtractPayload):
    """
    Extracts clean, readable text from a web page and returns it as plain text.
    No S3 writes or DB records: persistence is handled later by your upload Lambda.
    """
    url = str(payload.url)
    text = extract_relevant_text(url, payload.prompt or "", max_chars=payload.max_chars)
    if not text:
        return {"error": "no_content", "message": "Empty or invalid extraction"}
    return {
        "result": "ok",
        "url": url,
        "chars": len(text),
        "preview": text[:500] + ("..." if len(text) > 500 else ""),
        "content": text,
    }

# ===== Existing internet search endpoint (Serper.dev) =====
@app.post("/mcp/agent")
async def mcp_agent(request: Request):
    """
    Calls Serper.dev with a query, scrapes top organic results for short excerpts,
    and returns both a Markdown block and a structured evidence array.
    """
    if not SERPER_API_KEY:
        return {"error": "Serper API Key not loaded"}

    data = await request.json()
    prompt = data.get("prompt", "")
    agent_id = data.get("agentId", "")

    url = "https://google.serper.dev/search"
    headers = {"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"}
    payload = {"q": prompt}
    resp = requests.post(url, headers=headers, json=payload)
    serper_json = resp.json()

    evidences = []

    # Featured snippet if present
    if "answerBox" in serper_json:
        ab = serper_json["answerBox"]
        answer = ab.get("answer") or ab.get("snippet", "")
        if answer:
            evidences.append(
                {"title": "Featured Snippet", "snippet": answer, "link": None, "extracted": None}
            )

    # Process top N organic results
    if "organic" in serper_json and serper_json["organic"]:
        for r in serper_json["organic"][:NUM_PAGES_TO_SCRAPE]:
            t, s, l = r.get("title", ""), r.get("snippet", ""), r.get("link", "")
            extracted = extract_relevant_text(l, prompt, max_chars=400) if l else None
            evidences.append({"title": t, "snippet": s, "link": l, "extracted": extracted})

    # Build Markdown evidence block
    markdown_blocks = []
    for idx, e in enumerate(evidences, 1):
        block = []
        if e["title"]:
            block.append(f"**{e['title']}**")
        if e["snippet"]:
            block.append(e["snippet"])
        if e["link"]:
            block.append(f"[Source]({e['link']})")
        if e["extracted"]:
            block.append(f"*Extracted:*\n{e['extracted']}")
        markdown_blocks.append(f"[{idx}] " + "\n".join(block))

    result_md = "\n\n---\n\n".join(markdown_blocks)
    result_md = format_as_list(result_md)
    print(f"Internet search result:\n{result_md}")

    return {
        "result": "ok",
        "echo": data,
        "internet_search_result": result_md,
        "internet_search_evidence": evidences,
    }
