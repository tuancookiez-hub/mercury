import sys, json, os
# Read token
with open('/tmp/nous_token.txt') as f:
    token = f.read().strip()
os.environ['NEMOCLAW_INFERENCE_BASE_URL'] = 'https://inference-api.nousresearch.com/v1'
os.environ['NEMOCLAW_PROVIDER_KEY'] = token
os.environ['NEMOCLAW_MODEL'] = 'nvidia/nemotron-3-super-120b-a12b'
sys.path.insert(0, '/sandbox/shopper/scripts')
from buyer_agent_bridge import run_agent
result = run_agent('hi, who are you?', conversation_history=None)
print(json.dumps(result, default=str)[:500])
