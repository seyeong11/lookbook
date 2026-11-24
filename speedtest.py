import os, sys, time
from dotenv import load_dotenv
load_dotenv()
import truststore
truststore.inject_into_ssl()
from google import genai
from google.genai import types

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(timeout=60000))
arg = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")

if arg == "list":
    for m in client.models.list():
        if "flash" in m.name:
            print(m.name)
else:
    t = time.time()
    r = client.models.generate_content(model=arg, contents="한 문장으로 인사해줘")
    print(arg, round(time.time() - t, 1), "초:", r.text)