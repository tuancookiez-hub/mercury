#!/usr/bin/env python3
import urllib.request, json, ssl
# Test direct Nous access from container
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
try:
    req = urllib.request.Request("https://inference-api.nousresearch.com/v1/models")
    resp = urllib.request.urlopen(req, timeout=10, context=ctx)
    data = json.loads(resp.read())
    models = [m["id"] for m in data.get("data", [])][:5]
    print("MODELS:", models)
except Exception as e:
    print(f"ERROR: {e}")
