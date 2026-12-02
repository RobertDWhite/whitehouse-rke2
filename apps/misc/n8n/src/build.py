"""Build workflows/*.json from src/js/*.js.

Each Code node's script lives in src/js/<name>.js. A line
`//@include lib_x` pastes src/js/lib_x.js in its place (the Code node
sandbox has no imports). Run from anywhere:

    python3 apps/misc/n8n/src/build.py

then commit the regenerated workflows/*.json with the sources.
"""
import json
import re
import uuid
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE.parent / "workflows"


def js(name):
    text = (HERE / "js" / f"{name}.js").read_text()

    def include(match):
        return (HERE / "js" / f"{match.group(1)}.js").read_text().rstrip() + "\n"

    return re.sub(r"^//@include (\w+)\n", include, text, flags=re.M).rstrip() + "\n"


def nid(wf, name):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"n8n:{wf}:{name}"))


class Workflow:
    def __init__(self, wid, name, description):
        self.wid, self.name, self.description = wid, name, description
        self.nodes, self.connections = [], {}

    def add(self, name, ntype, version, pos, params, **extra):
        node = {"id": nid(self.wid, name), "name": name, "type": ntype, "typeVersion": version,
                "position": pos, "parameters": params}
        node.update(extra)
        self.nodes.append(node)
        return name

    def webhook(self, name, pos, path, method="POST", mode="onReceived"):
        params = {"httpMethod": method, "path": path, "responseMode": mode, "options": {}}
        if isinstance(method, list):
            params["multipleMethods"] = True
        return self.add(name, "n8n-nodes-base.webhook", 2.1, pos, params, webhookId=nid(self.wid, "hook:" + path))

    def code(self, name, pos, script, each=False, notes=None, on_error=None):
        params = {"jsCode": js(script)}
        if each:
            params["mode"] = "runOnceForEachItem"
        extra = {}
        if notes:
            extra.update(notes=notes, notesInFlow=True)
        if on_error:
            extra["onError"] = on_error
        return self.add(name, "n8n-nodes-base.code", 2, pos, params, **extra)

    def respond(self, name, pos):
        params = {"respondWith": "text", "responseBody": "={{ $json.html }}",
                  "options": {"responseCode": "={{ $json.status }}", "responseHeaders": {"entries": [
                      {"name": "Content-Type", "value": "text/html; charset=utf-8"},
                      {"name": "Cache-Control", "value": "no-store"}]}}}
        return self.add(name, "n8n-nodes-base.respondToWebhook", 1.5, pos, params)

    def schedule(self, name, pos, cron):
        return self.add(name, "n8n-nodes-base.scheduleTrigger", 1.2, pos,
                        {"rule": {"interval": [{"field": "cronExpression", "expression": cron}]}})

    def switch(self, name, pos, field, values):
        rules = []
        for value in values:
            rules.append({
                "conditions": {
                    "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
                    "conditions": [{"id": nid(self.wid, f"{name}:{value}"), "leftValue": f"={{{{ $json.{field} }}}}",
                                    "rightValue": value, "operator": {"type": "string", "operation": "equals"}}],
                    "combinator": "and",
                },
                "renameOutput": True,
                "outputKey": value,
            })
        return self.add(name, "n8n-nodes-base.switch", 3.2, pos, {"rules": {"values": rules}, "options": {}})

    def link(self, src, dst, out=0):
        outs = self.connections.setdefault(src, {"main": []})["main"]
        while len(outs) <= out:
            outs.append([])
        outs[out].append({"node": dst, "type": "main", "index": 0})

    def chain(self, *names):
        for a, b in zip(names, names[1:]):
            self.link(a, b)

    def action_endpoint(self, pos, path, script, label="Action link"):
        """GET shows a confirmation page; POST runs `script`. Both answer with HTML."""
        x, y = pos
        hook = self.webhook(label, [x, y + 100], path, method=["GET", "POST"], mode="responseNode")
        conf = self.code("Confirmation page", [x + 260, y], "confirm", each=True,
                         notes="GET only shows a confirm button; the action runs on POST.")
        run = self.code("Verify link and run", [x + 260, y + 200], script, each=True)
        resp = self.respond("Respond", [x + 520, y + 100])
        self.link(hook, conf, 0)
        self.link(hook, run, 1)
        self.link(conf, resp)
        self.link(run, resp)
        return hook

    def dump(self):
        doc = {
            "id": self.wid,
            "name": self.name,
            "active": True,
            "settings": {"executionOrder": "v1", "saveManualExecutions": True, "callerPolicy": "workflowsFromSameOwner"},
            "nodes": self.nodes,
            "connections": self.connections,
            "meta": {"description": self.description},
        }
        path = OUT / f"{self.wid}.json"
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
        print("wrote", path.name)


# ---------------------------------------------------------------- security
sec = Workflow(
    "secIpsTriage0001",
    "Security: IPS triage and block approval",
    "UniFi IPS events and Alertmanager security alerts -> whois/MISP/IntelOwl/Yeti enrichment -> "
    "local-LLM summary -> ntfy with signed Block/Ignore buttons -> UniFi block group; daily expiry.",
)
ips = sec.webhook("UniFi IPS events", [0, 0], "security/ips")
am = sec.webhook("Alertmanager security alerts", [0, 220], "security/alertmanager")
p_ips = sec.code("Parse IPS events", [240, 0], "sec_parse_ips")
p_am = sec.code("Find source IPs (labels + Loki)", [240, 220], "sec_parse_am")
tri = sec.code("Triage and dedupe", [500, 110], "sec_triage",
               notes="Skips blocked/ignored IPs and anything notified in the last SEC_RENOTIFY_HOURS.")
rdap = sec.code("Whois (RDAP)", [740, 110], "sec_rdap", each=True)
misp = sec.code("MISP lookup", [960, 110], "sec_misp", each=True)
iowl = sec.code("IntelOwl analyzers", [1180, 110], "sec_intelowl", each=True)
yeti = sec.code("Yeti lookup", [1400, 110], "sec_yeti", each=True)
llm = sec.code("Summarize (local LLM)", [1620, 110], "sec_summarize", each=True)
note = sec.code("Notify Matrix (Block / Ignore)", [1840, 110], "sec_notify", each=True)
sec.link(ips, p_ips)
sec.link(am, p_am)
sec.link(p_ips, tri)
sec.link(p_am, tri)
sec.chain(tri, rdap, misp, iowl, yeti, llm, note)

dec = sec.webhook("Decision link", [0, 520], "security/decision", method=["GET", "POST"], mode="responseNode")
conf = sec.code("Confirmation page", [260, 420], "confirm", each=True,
                notes="GET only shows a confirm button; the action runs on POST.")
apply_ = sec.code("Verify link and apply", [260, 620], "sec_decision", each=True)
resp = sec.respond("Respond", [520, 520])
sec.link(dec, conf, 0)
sec.link(dec, apply_, 1)
sec.link(conf, resp)
sec.link(apply_, resp)

sched = sec.schedule("Daily 04:15", [0, 760], "15 4 * * *")
exp = sec.code("Expire old blocks", [260, 760], "sec_expire")
sec.chain(sched, exp)
sec.dump()

# ---------------------------------------------------------------- media
med = Workflow(
    "mediaFilebotEvt1",
    "Media: FileBot events and clean-audio",
    "FileBot watcher events -> new library files get a clean-audio dry run and a Matrix report "
    "with a signed Write link; AMC failures get a Matrix notice with a signed Retry link.",
)
fb = med.webhook("FileBot watcher", [0, 0], "media/filebot")
parse = med.code("Parse events", [240, 0], "med_parse")
route = med.switch("Event type", [480, 0], "event", ["moved", "failed", "skipped", "run_failed"])
start = med.code("Start clean-audio dry run", [740, -120], "med_start")
wait = med.add("Wait", "n8n-nodes-base.wait", 1.1, [980, -120],
               {"amount": "={{ Number($env.CLEAN_AUDIO_POLL_MINUTES || 3) }}", "unit": "minutes"},
               webhookId=nid("mediaFilebotEvt1", "wait"))
check = med.code("Check job", [1200, -120], "med_check", each=True)
nxt = med.switch("Finished?", [1420, -120], "next", ["report", "wait", "give_up"])
report = med.code("Notify report (Write link)", [1680, -240], "med_report", each=True)
giveup = med.code("Notify still running", [1680, 0], "med_giveup", each=True)
fail = med.code("Notify failure (Retry link)", [740, 160], "med_failure")
med.link(fb, parse)
med.link(parse, route)
med.link(route, start, 0)
for i in (1, 2, 3):
    med.link(route, fail, i)
med.chain(start, wait, check, nxt)
med.link(nxt, report, 0)
med.link(nxt, wait, 1)
med.link(nxt, giveup, 2)

act = med.webhook("Action link", [0, 480], "media/action", method=["GET", "POST"], mode="responseNode")
conf2 = med.code("Confirmation page", [260, 380], "confirm", each=True,
                 notes="GET only shows a confirm button; the action runs on POST.")
run = med.code("Verify link and run", [260, 580], "med_action", each=True)
r2 = med.respond("Respond", [520, 480])
med.link(act, conf2, 0)
med.link(act, run, 1)
med.link(conf2, r2)
med.link(run, r2)
med.dump()

# ---------------------------------------------------------------- ops recovery
ops = Workflow(
    "opsRecovery00001",
    "Ops: recovery desk and daily digest",
    "Every 5 min: VPN pool down, DNS below 2 serving pods, crash loops, stuck IntelOwl jobs -> "
    "Server room with signed restart/flush links. Daily 08:30 digest of long-unhealthy apps, stores and CronJobs.",
)
ops.chain(ops.schedule("Every 5 minutes", [0, 0], "*/5 * * * *"),
          ops.code("Check cluster", [260, 0], "ops_check",
                   notes="Watchdogs heal the routine cases; this covers what they leave to a human."))
ops.chain(ops.schedule("Daily 08:30", [0, 200], "30 8 * * *"), ops.code("Daily digest", [260, 200], "ops_digest"))
ops.action_endpoint([0, 400], "ops/action", "ops_action")
ops.dump()

# ---------------------------------------------------------------- faces
faces = Workflow(
    "homeFaces0000001",
    "Home: unknown faces and presence",
    "Double Take matches -> unknown faces go to the Protect room with a Review page that trains Double Take; "
    "known faces while everyone is away are flagged.",
)
faces.chain(faces.schedule("Every 2 minutes", [0, 0], "*/2 * * * *"), faces.code("Check new matches", [260, 0], "face_poll"))
rv = faces.webhook("Review link", [0, 300], "face/review", method=["GET", "POST"], mode="responseNode")
show = faces.code("Review page", [260, 200], "face_review", each=True,
                  notes="GET shows the snapshot and name buttons; nothing changes until a button is pressed.")
train = faces.code("Train Double Take", [260, 400], "face_train", each=True)
fresp = faces.respond("Respond", [520, 300])
faces.link(rv, show, 0)
faces.link(rv, train, 1)
faces.link(show, fresp)
faces.link(train, fresp)
faces.dump()

# ---------------------------------------------------------------- HA health
hh = Workflow("homeHealth000001", "Home: weekly device health",
              "Sunday 10:00: Home Assistant devices with unavailable entities and low batteries, compared with last week.")
hh.chain(hh.schedule("Sunday 10:00", [0, 0], "0 10 * * 0"), hh.code("Device health report", [260, 0], "home_health"))
hh.dump()

# ---------------------------------------------------------------- arr + tautulli
arr = Workflow("mediaArrEvents01", "Media: new arrivals and weekly Plex summary",
               "Radarr/Sonarr import webhooks -> 'Now available' in the Media room (episodes grouped per series); "
               "Sunday 18:00 Tautulli summary.")
arr.chain(arr.webhook("Radarr / Sonarr import", [0, 0], "media/arr"), arr.code("Handle import", [260, 0], "arr_event"))
arr.chain(arr.schedule("Every 2 minutes", [0, 200], "*/2 * * * *"), arr.code("Send grouped episodes", [260, 200], "arr_flush"))
arr.chain(arr.schedule("Sunday 18:00", [0, 400], "0 18 * * 0"), arr.code("Plex weekly summary", [260, 400], "tautulli_weekly"))
arr.dump()

# ---------------------------------------------------------------- deliveries
dl = Workflow("homeDeliveries01", "Home: deliveries",
              "Every 10 minutes: Home Assistant Mail and Packages sensors -> out for delivery / delivered / "
              "exception / USPS mail count in the delivery room.")
dl.chain(dl.schedule("Every 10 minutes", [0, 0], "*/10 * * * *"), dl.code("Check deliveries", [260, 0], "delivery_poll"))
dl.dump()

# ---------------------------------------------------------------- qbittorrent
qb = Workflow("mediaQbitStall01", "Media: stalled torrents",
              "Every 15 minutes: NAS qBittorrent torrents stalled or errored for QBIT_STALL_HOURS -> Media room.")
qb.chain(qb.schedule("Every 15 minutes", [0, 0], "*/15 * * * *"), qb.code("Check torrents", [260, 0], "qbit_stalled"))
qb.dump()
