"""Stops a box copy of a Railway-hosted bot from connecting (two copies = double replies).
Active only while /data/discord/railway_hosting.json exists on the box. On Railway itself
(RAILWAY_ENVIRONMENT_NAME is set) it does nothing."""
import os, sys
if ((os.path.exists("/data/discord/railway_hosting.json") or os.path.exists("/data/discord/fadehost_hosting.json")) and not os.environ.get("RAILWAY_ENVIRONMENT_NAME")
        and os.path.basename(sys.argv[0] or "") in ("gateway.py", "mod_gateway.py", "apply_gateway.py")):
    print("This bot runs on Railway (service grok-bots); not starting a box copy. "
          "Deploy code changes with: bash /data/discord/railway_deploy.sh", flush=True)
    sys.exit(0)
