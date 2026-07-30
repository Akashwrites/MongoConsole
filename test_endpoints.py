import asyncio
import httpx
import uvicorn
import threading
import time

def run_server():
    uvicorn.run("app:app", host="127.0.0.1", port=8000, log_level="error")

thread = threading.Thread(target=run_server, daemon=True)
thread.start()
time.sleep(2)  # give it time to start

def check_endpoints():
    try:
        r = httpx.get("http://127.0.0.1:8000/api/health")
        print("Health status code:", r.status_code)
        print("Health body:", r.text)

        r = httpx.get("http://127.0.0.1:8000/api/llm/status")
        print("LLM Status code:", r.status_code)
        print("LLM Status body:", r.text)
    except Exception as e:
        print("Error:", e)

check_endpoints()
