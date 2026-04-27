"""Start an ngrok tunnel and print the public URL to use as BASE_URL."""

import os
import sys
import time

from dotenv import load_dotenv

load_dotenv(override=True)

import ngrok

authtoken = os.environ.get("NGROK_AUTHTOKEN")
if not authtoken or authtoken.startswith("PASTE") or authtoken.startswith("your_"):
    print("\nERROR: NGROK_AUTHTOKEN is not set in your .env file.")
    print("  1. Sign up free at https://ngrok.com")
    print("  2. Copy your authtoken from the dashboard")
    print("  3. Set it as NGROK_AUTHTOKEN=<token> in your .env")
    sys.exit(1)

print("\nStarting ngrok tunnel to localhost:7014 ...")
try:
    listener = ngrok.forward(7014, authtoken=authtoken)
    public_url = listener.url()
except ValueError as e:
    # Tunnel already exists — extract the URL from the error message
    import re
    match = re.search(r"'(https://[^']+)'", str(e))
    if match:
        public_url = match.group(1)
        print(f"(Reusing existing tunnel)")
    else:
        raise

print(f"\nTunnel ready: {public_url}")
print(f"\nNow update your .env:")
print(f"  BASE_URL={public_url}")
print("\nKeep this terminal open while the API server is running.")
print("Press Ctrl+C to stop the tunnel.\n")

try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    print("\nTunnel stopped.")
    ngrok.disconnect(public_url)
