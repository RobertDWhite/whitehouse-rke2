"""Generate the Threat Command wallboard and its two investigation dashboards.

    python3 observability/observability/security/threat_dashboards.py

writes grafana_dashboards/security-{threat-command,ip,device}.json. Do not
hand-edit those files; change this generator and re-run it (tests check that
the committed JSON matches).

Data sources (see security/README.md):
  {job="unifi_flows"}           every flow the UniFi gateway blocked (JSON, one record per flow)
  {job="crowdsec_decisions"}    CrowdSec ban decisions (logfmt, alert context)
  {job="security_correlation"}  what each banned IP did through Envoy before the ban (JSON)
  {source="syscall"}            Falco runtime events
  Envoy Gateway access logs, Prometheus ALERTS / kube-state-metrics / Trivy / CrowdSec metrics
"""

import json
from pathlib import Path

PROM = {"type": "prometheus", "uid": "ffbp5qeorery8b"}
LOKI = {"type": "loki", "uid": "ffbp5mct1w0lcb"}
OUT = Path(__file__).resolve().parents[1] / "grafana_dashboards"

FLOWS = '{job="unifi_flows"} | json'
DECISIONS = '{job="crowdsec_decisions"} | logfmt'
CORRELATION = '{job="security_correlation", kind="crowdsec_ban"} | json'
ENVOY = '{namespace="envoy-gateway-system", container="envoy"}'
INBOUND = 'scope="inbound"'
FALCO_WARN = '{source="syscall", priority=~"Warning|Error|Critical|Alert|Emergency"}'

IP_LINK = "/d/security-ip/security-ip?var-ip=${__value.raw}&${__url_time_range}"
DEVICE_LINK = "/d/security-device/security-device?var-device=${__value.raw}&${__url_time_range}"

RED, ORANGE, YELLOW, GREEN, BLUE, PURPLE, GREY = "#ff466f", "#ff9830", "#fade2a", "#73bf69", "#5794f2", "#b877d9", "#8e8e8e"


# --------------------------------------------------------------------------- queries

def loki(expr, ref="A", instant=True, legend=""):
    target = {"datasource": LOKI, "refId": ref, "expr": expr, "queryType": "instant" if instant else "range"}
    if legend:
        target["legendFormat"] = legend
    return target


def prom(expr, ref="A", instant=True, legend="", fmt=None):
    target = {"datasource": PROM, "refId": ref, "expr": expr, "instant": instant, "range": not instant}
    if legend:
        target["legendFormat"] = legend
    if fmt:
        target["format"] = fmt
    return target


def attempts(selector, by, window="$__range"):
    """Sum of blocked connection attempts (UniFi aggregates repeats into one flow with a count)."""
    return f"sum by ({by}) (sum_over_time({FLOWS} | {selector} | unwrap count [{window}]))" if by else \
        f"sum(sum_over_time({FLOWS} | {selector} | unwrap count [{window}]))"


# --------------------------------------------------------------------------- panels

class Layout:
    def __init__(self):
        self.y, self.next_id, self.panels = 0, 1, []

    def row(self, height, *panels):
        x = 0
        for width, panel in panels:
            panel["id"] = self.next_id
            panel["gridPos"] = {"x": x, "y": self.y, "w": width, "h": height}
            self.next_id += 1
            x += width
            self.panels.append(panel)
        self.y += height

    def section(self, title):
        self.panels.append({"id": self.next_id, "type": "row", "title": title, "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.next_id += 1
        self.y += 1


def thresholds(*steps):
    return {"mode": "absolute", "steps": [{"color": color, "value": value} for value, color in steps]}


def stat(title, targets, description, steps=((None, GREEN),), unit="short", calc="lastNotNull",
         mappings=None, graph=False, decimals=0):
    return {
        "type": "stat", "title": title, "description": description, "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "thresholds": thresholds(*steps),
                                     "color": {"mode": "thresholds"}, "mappings": mappings or [],
                                     "noValue": "0"}, "overrides": []},
        "options": {"reduceOptions": {"calcs": [calc], "fields": "", "values": False}, "colorMode": "background",
                    "graphMode": "area" if graph else "none", "justifyMode": "center", "textMode": "value",
                    "orientation": "auto", "wideLayout": True, "showPercentChange": False},
    }


def link_override(field, url, title):
    return {"matcher": {"id": "byName", "options": field},
            "properties": [{"id": "links", "value": [{"title": title, "url": url}]}]}


def table(title, targets, description, rename=None, order=None, hide=(), links=(), sort="Value",
          value_name="Value", extra_overrides=(), merge=True, cell_bar=True, numeric=()):
    rename = dict(rename or {})
    transformations = [{"id": "labelsToFields", "options": {"mode": "columns"}}]
    if merge:
        transformations.append({"id": "merge", "options": {}})
    if numeric:
        transformations.append({"id": "convertFieldType", "options": {
            "conversions": [{"targetField": field, "destinationType": "number"} for field in numeric]}})
    if sort:
        transformations.append({"id": "sortBy", "options": {"sort": [{"field": sort, "desc": True}]}})
    exclude = {"Time": True, **{name: True for name in hide}}
    organize = {"excludeByName": exclude, "renameByName": rename}
    if order:
        organize["indexByName"] = {name: index for index, name in enumerate(order)}
    transformations.append({"id": "organize", "options": organize})
    overrides = [link_override(rename.get(field, field), url, text) for field, url, text in links]
    if cell_bar:
        overrides.append({"matcher": {"id": "byName", "options": rename.get(value_name, value_name)},
                          "properties": [{"id": "custom.cellOptions",
                                          "value": {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}},
                                         {"id": "color", "value": {"mode": "continuous-BlPu"}}]})
    return {
        "type": "table", "title": title, "description": description, "targets": targets,
        "transformations": transformations,
        "fieldConfig": {"defaults": {"custom": {"align": "auto", "filterable": True, "inspect": True},
                                     "thresholds": thresholds((None, GREEN))},
                        "overrides": overrides + list(extra_overrides)},
        "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
    }


def bars(title, targets, description, unit="short", color=BLUE, links=()):
    panel = {
        "type": "bargauge", "title": title, "description": description, "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "min": 0, "color": {"mode": "fixed", "fixedColor": color},
                                     "thresholds": thresholds((None, color)), "decimals": 0,
                                     "links": [{"title": text, "url": url} for url, text in links]},
                        "overrides": []},
        "options": {"displayMode": "gradient", "orientation": "horizontal", "showUnfilled": True,
                    "valueMode": "color", "namePlacement": "left", "sizing": "auto", "minVizHeight": 14,
                    "maxVizHeight": 22, "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
    }
    return panel


def series(title, targets, description, stack=True, unit="short", bars_style=True, overrides=()):
    return {
        "type": "timeseries", "title": title, "description": description, "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "palette-classic"},
                                     "custom": {"drawStyle": "bars" if bars_style else "line", "fillOpacity": 70,
                                                "lineWidth": 1, "stacking": {"mode": "normal" if stack else "none"},
                                                "barAlignment": 0, "showPoints": "never", "spanNulls": False}},
                        "overrides": list(overrides)},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def color_override(name, color):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]}


def text(content, title=""):
    return {"type": "text", "title": title, "transparent": True,
            "options": {"mode": "markdown", "content": content}}


def logs(title, target, description):
    return {"type": "logs", "title": title, "description": description, "targets": [target],
            "options": {"showTime": True, "wrapLogMessage": True, "prettifyLogMessage": False,
                        "enableLogDetails": True, "sortOrder": "Descending", "dedupStrategy": "none"}}


def geomap(title, description, layers, targets):
    return {
        "type": "geomap", "title": title, "description": description, "targets": targets,
        "transformations": [
            {"id": "labelsToFields", "options": {"mode": "columns"}},
            {"id": "convertFieldType", "options": {"conversions": [
                {"targetField": "lat", "destinationType": "number"},
                {"targetField": "lon", "destinationType": "number"}]}},
            {"id": "organize", "options": {"excludeByName": {"Time": True}, "renameByName": {"Value": "Attempts"}}},
        ],
        "fieldConfig": {"defaults": {"links": [{"title": "Investigate ${__data.fields.ip}",
                                                "url": "/d/security-ip/security-ip?var-ip=${__data.fields.ip}&${__url_time_range}"}]},
                        "overrides": []},
        "options": {
            "view": {"id": "coords", "lat": 25, "lon": 10, "zoom": 1.6},
            "basemap": {"type": "carto", "name": "Dark atlas", "config": {"theme": "dark", "showLabels": False}},
            "controls": {"showZoom": True, "showAttribution": True, "mouseWheelZoom": False},
            "tooltip": {"mode": "details"},
            "layers": [{
                "name": name, "type": "markers", "filterData": {"id": "byRefId", "options": ref},
                "location": {"mode": "coords", "latitude": "lat", "longitude": "lon"}, "tooltip": True,
                "config": {"showLegend": True, "style": {
                    "color": {"fixed": color}, "opacity": 0.75,
                    "size": {"field": "Attempts", "fixed": 6, "min": 4, "max": 26},
                    "symbol": {"fixed": "img/icons/marker/circle.svg", "mode": "fixed"}}},
            } for name, ref, color in layers],
        },
    }


def dashboard(uid, title, description, panels, variables=(), links=(), time_from="now-7d", refresh="5m",
              annotations=()):
    return {
        "uid": uid, "title": title, "description": description, "schemaVersion": 39, "version": 1,
        "tags": ["soc", "security"], "editable": False, "timezone": "browser", "graphTooltip": 1,
        "time": {"from": time_from, "to": "now"}, "refresh": refresh,
        "links": list(links),
        "templating": {"list": list(variables)},
        "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                                  "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
                                  "name": "Annotations & Alerts", "type": "dashboard"}, *annotations]},
        "panels": panels,
    }


def textbox(name, label, description, default=""):
    return {"type": "textbox", "name": name, "label": label, "description": description, "query": default,
            "current": {"text": default, "value": default}, "options": [{"selected": True, "text": default,
                                                                         "value": default}], "hide": 0}


def custom(name, label, options, description):
    first_text, first_value = options[0]
    return {"type": "custom", "name": name, "label": label, "description": description, "hide": 0,
            "query": ",".join(f"{text} : {value}" for text, value in options),
            "current": {"text": first_text, "value": first_value},
            "options": [{"selected": index == 0, "text": text, "value": value}
                        for index, (text, value) in enumerate(options)]}


NAV = [
    {"title": "Threat Command", "type": "link", "url": "/d/security-threat-command/security-threat-command",
     "keepTime": True},
    {"title": "IP investigation", "type": "link", "url": "/d/security-ip/security-ip", "keepTime": True},
    {"title": "Device investigation", "type": "link", "url": "/d/security-device/security-device", "keepTime": True},
    {"title": "Runtime evidence (SOC)", "type": "link", "url": "/d/security-soc/security-soc", "keepTime": True},
    {"title": "Security posture", "type": "link", "url": "/d/security-operations", "keepTime": True},
]

ALERT_ANNOTATION = {
    "datasource": PROM, "enable": True, "iconColor": RED, "name": "Critical security alerts",
    "expr": 'ALERTS{security="true",alertstate="firing",severity="critical"}', "step": "60s",
    "titleFormat": "{{alertname}}", "textFormat": "{{category}} {{hostname}}{{namespace}}",
    "useValueForTime": False,
}


# --------------------------------------------------------------------------- wallboard

def threat_command():
    review = "$review"
    page = Layout()
    page.row(3, (24, text(
        "# THREAT COMMAND\n"
        "**Edge** UniFi gateway blocks (region, firewall, IPS signatures) · **Web** CrowdSec decisions on Envoy "
        "logs · **Runtime** Falco · **Coverage** sensor health. Click any IP or device to investigate it. "
        "*Reviewed false positives* come from `security/unifi-flow-expected.json`; the filter above hides them.")))

    page.row(4,
             (3, stat("CRITICAL NOW", [prom('count(ALERTS{security="true",alertstate="firing",severity="critical",'
                                            'category!="telemetry_health"}) or vector(0)')],
                      "Critical security alerts firing now (Falco, audit, auth).", ((None, GREEN), (1, RED)))),
             (3, stat("VISIBILITY FAULTS", [prom(
                 '(count(ALERTS{security="true",alertstate="firing",category="telemetry_health"} or '
                 'ALERTS{alertstate="firing",alertname=~"FalcoMissingOnReadyNode|FleetAllReplicasDown|'
                 'CrowdSecEnvoyBouncerUnavailable|CrowdSecEnvoyDecisionsStale"}) or vector(0)) + '
                 '(sum(kube_daemonset_status_desired_number_scheduled{daemonset=~"crowdsec-agent|falco|promtail"} - '
                 'kube_daemonset_status_number_ready{daemonset=~"crowdsec-agent|falco|promtail"}) or vector(0))')],
                 "Telemetry-health alerts plus sensor pods (CrowdSec agents, Falco, Promtail) that are scheduled "
                 "but not ready. Missing telemetry is not a clean bill of health.", ((None, GREEN), (1, ORANGE)))),
             (3, stat("INBOUND BLOCKED", [loki(attempts('scope="inbound"', "", "$__auto"), instant=False)],
                      "Connection attempts from the internet the gateway dropped (region, firewall, IPS).",
                      ((None, BLUE),), calc="sum", graph=True)),
             (3, stat("ATTACKER IPs", [loki(f'count(sum by (remote_ip) (count_over_time({FLOWS} | scope="inbound" '
                                            '[$__range])))')],
                      "Distinct internet addresses whose traffic was blocked inbound.", ((None, PURPLE),))),
             (3, stat("IPS TO REVIEW", [loki(f'sum(count_over_time({FLOWS} | policy="signature" | {review} '
                                             '[$__auto]))', instant=False)],
                      "IPS signature blocks that are not a reviewed false positive.",
                      ((None, GREEN), (1, YELLOW)), calc="sum", graph=True)),
             (3, stat("OWN TRAFFIC BLOCKED", [loki(f'sum(count_over_time({FLOWS} | policy="signature" | '
                                                   f'scope!="inbound" | {review} [$__range]))')],
                      "IPS signatures dropping traffic that starts inside your network: either a compromised "
                      "device or (usually) a false positive breaking one of your own services.",
                      ((None, GREEN), (1, ORANGE)))),
             (3, stat("CROWDSEC BANS", [loki(f'sum(count_over_time({DECISIONS} [$__range]))')],
                      "Local CrowdSec ban decisions from Envoy access-log scenarios.", ((None, BLUE),))),
             (3, stat("SERVED BEFORE BAN", [loki('sum(count_over_time({job="security_correlation", '
                                                 'kind="crowdsec_ban"} | json | served="true" [$__range]))')],
                      "Banned addresses that received a 2xx on something other than a landing page in the 24h "
                      "before the ban. Read these first.", ((None, GREEN), (1, RED)))))

    page.section("01 / WHO IS KNOCKING")
    page.row(14,
             (16, geomap("GLOBAL THREAT ORIGINS",
                         "Inbound blocked traffic (UniFi) and CrowdSec bans by source location (local GeoLite2). "
                         "Marker size = attempts. Click a marker to investigate that address.",
                         [("UniFi edge blocks", "A", RED), ("CrowdSec bans", "B", YELLOW)],
                         [loki(attempts('scope="inbound" | remote_lat!="" | label_format ip=remote_ip, '
                                        'lat=remote_lat, lon=remote_lon, country=remote_country',
                                        "ip, country, lat, lon"), "A"),
                          loki(f'sum by (ip, country, lat, lon) (count_over_time({DECISIONS} | lat!="" | lat!="0" '
                               '[$__range]))', "B")])),
             (8, table("TOP ATTACKERS", [loki(f'topk(30, {attempts(INBOUND, "remote_ip, remote_country")})')],
                       "Internet sources with the most blocked attempts. Click to see everything that address did.",
                       rename={"remote_ip": "Address", "remote_country": "CC", "Value": "Attempts"},
                       order=["remote_ip", "remote_country", "Value"], links=[("remote_ip", IP_LINK, "Investigate")])))
    page.row(9,
             (8, bars("WHAT THEY TARGET", [loki(f'topk(12, {attempts(INBOUND, "proto, dst_port, service, local_zone")})',
                                                legend="{{proto}}/{{dst_port}} {{service}} → {{local_zone}}")],
                      "Inbound ports and services attackers try, and which zone they hit. This is your exposure.",
                      color=ORANGE)),
             (8, bars("COUNTRIES", [loki(f'topk(12, {attempts(INBOUND, "remote_country")})',
                                         legend="{{remote_country}}")],
                      "Inbound blocked attempts by source country.", color=RED)),
             (8, series("DEFENCE LAYERS", [loki(attempts('scope="inbound"', "policy", "$__auto"), instant=False,
                                                legend="{{policy}}")],
                        "Which gateway layer stopped inbound traffic over time: region blocking, firewall "
                        "policy, IPS signature, conntrack.",
                        overrides=[color_override("region_blocking", BLUE), color_override("firewall_policy", PURPLE),
                                   color_override("signature", RED), color_override("conntrack", GREY)])))

    page.section("02 / WHAT THE IPS IS CATCHING")
    page.row(10,
             (13, table("IPS SIGNATURES",
                        [loki(f'sum by (sig_id, sig, sig_cat, scope, fp) (count_over_time({FLOWS} | policy="signature" '
                              f'| {review} [$__range]))')],
                        "Every IPS signature that fired, by direction. fp = reviewed false-positive id "
                        "(security/unifi-flow-expected.json); blank means it still needs a look.",
                        rename={"sig_id": "SID", "sig": "Signature", "sig_cat": "Category", "scope": "Scope",
                                "fp": "Reviewed as", "Value": "Flows"},
                        order=["sig", "Value", "scope", "sig_cat", "fp", "sig_id"])),
             (11, table("IPS BLOCKING YOUR OWN TRAFFIC",
                        [loki(f'sum by (local_name, local_ip, dst_ip, dst_port, sig) (count_over_time({FLOWS} | '
                              f'policy="signature" | scope!="inbound" | {review} [$__range]))')],
                        "Signatures dropping traffic that starts inside the network. Usually a false positive "
                        "silently breaking a service (fix with an IPS suppression), occasionally a compromised "
                        "device. Click the device to see what else it does.",
                        rename={"local_name": "Device", "local_ip": "Device IP", "dst_ip": "Destination",
                                "dst_port": "Port", "sig": "Signature", "Value": "Flows"},
                        order=["local_name", "local_ip", "dst_ip", "dst_port", "sig", "Value"],
                        links=[("local_ip", DEVICE_LINK, "Investigate device"), ("dst_ip", IP_LINK, "Investigate")])))

    page.section("03 / OUTBOUND & LATERAL")
    page.row(9,
             (9, table("DEVICES WITH BLOCKED OUTBOUND",
                       [loki(f'topk(25, sum by (local_name, local_ip, local_net, policy) (sum_over_time({FLOWS} | '
                             f'scope="outbound" | {review} | unwrap count [$__range])))')],
                       "Inside devices whose traffic to the internet was dropped, by the layer that dropped it. "
                       "Sudden new rows are worth a look (malware beacons, misconfigured apps).",
                       rename={"local_name": "Device", "local_ip": "IP", "local_net": "Network", "policy": "Layer",
                               "Value": "Attempts"},
                       order=["local_name", "local_ip", "local_net", "policy", "Value"],
                       links=[("local_ip", DEVICE_LINK, "Investigate device")])),
             (7, bars("BLOCKED DESTINATIONS", [loki(f'topk(12, sum by (remote_country, dst_port, proto) '
                                                    f'(sum_over_time({FLOWS} | scope="outbound" | {review} '
                                                    f'| unwrap count [$__range])))',
                                                    legend="{{remote_country}} {{proto}}/{{dst_port}}")],
                      "Where blocked outbound traffic was going (country, protocol/port).", color=PURPLE)),
             (8, table("LATERAL (INSIDE → INSIDE) BLOCKS",
                       [loki(f'topk(25, sum by (src_zone, dst_zone, dst_port, policy) (sum_over_time({FLOWS} | '
                             f'scope="internal" | {review} | unwrap count [$__range])))')],
                       "Blocked traffic between internal zones (guest/IoT → cluster etc.). Expected policy denials "
                       "and the occasional device probing where it should not.",
                       rename={"src_zone": "From", "dst_zone": "To", "dst_port": "Port", "policy": "Layer",
                               "Value": "Attempts"},
                       order=["src_zone", "dst_zone", "dst_port", "policy", "Value"])))

    page.section("04 / WEB EDGE (CROWDSEC)")
    page.row(9,
             (6, bars("BAN SCENARIOS", [loki(f'topk(10, sum by (scenario) (count_over_time({DECISIONS} [$__range])))',
                                             legend="{{scenario}}")],
                      "What got addresses banned.", color=YELLOW)),
             (12, table("BANS & WHAT THEY REACHED",
                        [loki('sum by (ip, scenario, country, asname, host, requests, s2xx, s4xx, served) '
                              '(count_over_time({job="security_correlation", kind="crowdsec_ban"} | json '
                              'host="hosts[0].host", ip="ip", scenario="scenario", country="country", '
                              'asname="asname", requests="requests", s2xx="s2xx", s4xx="s4xx", served="served" '
                              '[$__range]))')],
                        "Each ban with the Envoy traffic from that address in the 24h before it: top host, request "
                        "count and status classes. served = got 2xx beyond the landing page.",
                        rename={"ip": "Address", "scenario": "Scenario", "country": "CC", "asname": "Network",
                                "host": "Top host", "requests": "Requests", "s2xx": "2xx", "s4xx": "4xx",
                                "served": "Served", "Value": "Decisions"},
                        order=["ip", "country", "asname", "scenario", "host", "requests", "s2xx", "s4xx", "served"],
                        hide=["Value"], sort="requests", numeric=["requests", "s2xx", "s4xx"], cell_bar=False,
                        links=[("ip", IP_LINK, "Investigate")],
                        extra_overrides=[{"matcher": {"id": "byName", "options": "Served"}, "properties": [
                            {"id": "mappings", "value": [{"type": "value", "options": {
                                "true": {"text": "SERVED", "color": RED}, "false": {"text": "no", "color": GREEN}}}]},
                            {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}])),
             (3, stat("BLOCKLIST", [prom('sum(cs_active_decisions) or vector(0)')],
                      "Active CrowdSec decisions (community blocklist + local bans) held by LAPI.",
                      ((None, BLUE),))),
             (3, stat("ENFORCEMENT", [prom('sum(rate(bouncer_requests_total[15m])) or vector(0)')],
                      "Requests per second checked by the CrowdSec Envoy bouncer. 0 means bans are recorded but "
                      "not enforced on production routes (the bouncer is attached to canary routes only).",
                      ((None, ORANGE), (0.001, GREEN)), unit="reqps", decimals=2,
                      mappings=[{"type": "value", "options": {"0": {"text": "DETECT ONLY", "color": ORANGE}}}])))

    page.section("05 / RUNTIME & CLUSTER")
    page.row(9,
             (9, series("FALCO WARNING+ BY PRIORITY", [loki(f'sum by (priority) (count_over_time({FALCO_WARN} '
                                                             '[$__auto]))', instant=False, legend="{{priority}}")],
                        "Falco runtime events at Warning or above (expected activity included; the SOC dashboard "
                        "splits expected / actionable).",
                        overrides=[color_override("Warning", YELLOW), color_override("Error", ORANGE),
                                   color_override("Critical", RED)])),
             (8, table("RUNTIME NOISE × VULNERABLE IMAGES",
                       [loki(f'sum by (k8s_ns_name) (count_over_time({FALCO_WARN} [$__range]))', "A"),
                        prom('sum by (k8s_ns_name) (label_replace(trivy_image_vulnerabilities{severity="Critical"}, '
                             '"k8s_ns_name", "$1", "namespace", "(.*)"))', "B", fmt="table")],
                       "Falco Warning+ events per namespace next to critical image CVEs there. Runtime alerts in "
                       "a namespace that also runs vulnerable images deserve priority.",
                       rename={"k8s_ns_name": "Namespace", "Value #A": "Falco events", "Value #B": "Critical CVEs"},
                       order=["k8s_ns_name", "Value #A", "Value #B"], sort="Value #A", value_name="Value #A",
                       links=[("k8s_ns_name", "/d/security-soc/security-soc?${__url_time_range}", "Runtime evidence")])),
             (7, table("ACTIVE DETECTION QUEUE",
                       [prom('count by (severity, category, alertname) (ALERTS{security="true",alertstate="firing"})',
                             fmt="table")],
                       "Security alerts firing now.",
                       rename={"severity": "Severity", "alertname": "Detection", "category": "Category",
                               "Value": "Instances"},
                       order=["severity", "alertname", "category", "Value"], merge=False, cell_bar=False)))

    page.section("06 / SENSOR COVERAGE")
    page.row(7,
             (8, table("SENSOR PODS READY",
                       [prom('sum by (daemonset) (kube_daemonset_status_number_ready{daemonset=~"crowdsec-agent|'
                             'falco|promtail|node-exporter"})', "A", fmt="table"),
                        prom('sum by (daemonset) (kube_daemonset_status_desired_number_scheduled{daemonset=~'
                             '"crowdsec-agent|falco|promtail|node-exporter"})', "B", fmt="table")],
                       "Per-node sensors that are scheduled vs actually ready. A gap means a node is unwatched.",
                       rename={"daemonset": "Sensor", "Value #A": "Ready", "Value #B": "Desired"},
                       order=["daemonset", "Value #A", "Value #B"], sort=None, cell_bar=False)),
             (8, bars("FEED FRESHNESS (LAST 30 MIN)", [
                 loki('sum(count_over_time({job="unifi_ips_health"} |= "status=ok" [30m])) or vector(0)', "A",
                      legend="UniFi collector heartbeats"),
                 loki('sum(count_over_time({source="syscall"}[30m])) or vector(0)', "B", legend="Falco events"),
                 loki('sum(count_over_time({job="kube-audit"}[30m])) or vector(0)', "C", legend="Kube audit"),
                 loki('sum(count_over_time({job="syslog"}[30m])) or vector(0)', "D", legend="Syslog"),
                 loki('sum(count_over_time({source_type="endpoint"} |= "soc_heartbeat" [30m])) or vector(0)', "E",
                      legend="Fleet heartbeats"),
                 loki(f'sum(count_over_time({ENVOY} [5m])) or vector(0)', "F", legend="Envoy access log (5m)")],
                 "Records received per feed. Zero means the feed is down, not that nothing happened.",
                 color=GREEN)),
             (8, table("SCRAPE HEALTH",
                       [prom('min by (job) (up{job=~"crowdsec|crowdsec-agents|crowdsec-envoy-bouncer|falco|'
                             'falcosidekick|promtail"})', fmt="table")],
                       "Prometheus scrape status per sensor (1 = up).",
                       rename={"job": "Source", "Value": "Up"}, order=["job", "Value"], merge=False, cell_bar=False,
                       sort=None,
                       extra_overrides=[{"matcher": {"id": "byName", "options": "Up"}, "properties": [
                           {"id": "mappings", "value": [{"type": "value", "options": {
                               "1": {"text": "UP", "color": GREEN}, "0": {"text": "DOWN", "color": RED}}}]},
                           {"id": "custom.cellOptions", "value": {"type": "color-background"}}]}])))

    variables = [custom("review", "Reviewed false positives",
                        [("Hide", 'fp=""'), ("Show", 'fp=~".*"')],
                        "Hide flows classified by the expected-flow registry.")]
    return dashboard("security-threat-command", "Security Threat Command",
                     "SOC wallboard: who is attacking, what the edge blocks, what slips through, and whether "
                     "every sensor is reporting. Drill into any IP or device.",
                     page.panels, variables, NAV, time_from="now-7d", refresh="5m", annotations=[ALERT_ANNOTATION])


# --------------------------------------------------------------------------- IP investigation

def ip_investigation():
    ip_flows = f'{{job="unifi_flows"}} |= `"${{ip}}"` | json | src_ip="${{ip}}" or dst_ip="${{ip}}"'
    ip_envoy = f'{ENVOY} |= `"downstream_remote_address":"${{ip}}:` | json code="response_code", ' \
               'host="[\\":authority\\"]", path="[\\"x-envoy-origin-path\\"]", method="method", ' \
               'ua="[\\"user-agent\\"]", bytes="bytes_sent"'
    ip_decisions = f'{{job="crowdsec_decisions"}} |= `${{ip}}` | logfmt | ip="${{ip}}"'
    page = Layout()
    page.row(4, (24, text(
        "# IP INVESTIGATION · `${ip}`\n"
        "Everything this address did across the gateway (UniFi), the web edge (CrowdSec, Envoy) in the selected "
        "window. **Reputation:** [CrowdSec CTI](https://app.crowdsec.net/cti/${ip}) · "
        "[AbuseIPDB](https://www.abuseipdb.com/check/${ip}) · [GreyNoise](https://viz.greynoise.io/ip/${ip}) · "
        "[Shodan](https://www.shodan.io/host/${ip}) · [ipinfo](https://ipinfo.io/${ip}) "
        "(opening a link sends the address to that service).")))
    page.row(4,
             (5, stat("GATEWAY BLOCKS", [loki(f'sum(sum_over_time({ip_flows} | unwrap count [$__range]))')],
                      "Connection attempts involving this address that UniFi dropped.", ((None, BLUE),))),
             (5, stat("CROWDSEC DECISIONS", [loki(f'sum(count_over_time({ip_decisions} [$__range]))')],
                      "Ban decisions for this address.", ((None, GREEN), (1, YELLOW)))),
             (5, stat("WEB REQUESTS", [loki(f'sum(count_over_time({ip_envoy} [$__range]))')],
                      "Requests from this address through Envoy Gateway.", ((None, BLUE),))),
             (5, stat("ANSWERED 2XX", [loki(f'sum(count_over_time({ip_envoy} | code=~"2.." [$__range]))')],
                      "Requests from this address that got a successful response.", ((None, GREEN), (1, ORANGE)))),
             (4, stat("HOSTS TOUCHED", [loki(f'count(sum by (host) (count_over_time({ip_envoy} [$__range])))')],
                      "Distinct virtual hosts this address requested.", ((None, BLUE),))))
    page.row(8,
             (24, series("ACTIVITY TIMELINE", [
                 loki(f'sum by (policy) (sum_over_time({ip_flows} | unwrap count [$__auto]))', "A", False,
                      "gateway: {{policy}}"),
                 loki(f'sum by (code) (count_over_time({ip_envoy} | label_format code=`{{{{ substr 0 1 .code }}}}xx` '
                      '[$__auto]))', "B", False, "web: {{code}}"),
                 loki(f'sum(count_over_time({ip_decisions} [$__auto]))', "C", False, "crowdsec ban")],
                 "Gateway blocks, web requests by status class and ban decisions over time. Look for requests "
                 "that continue after a ban, or 2xx right before one.",
                 overrides=[color_override("crowdsec ban", RED), color_override("web: 2xx", GREEN),
                            color_override("web: 4xx", YELLOW), color_override("web: 5xx", ORANGE)])))
    page.section("GATEWAY (UNIFI)")
    page.row(9,
             (14, table("BLOCKED FLOWS",
                        [loki(f'sum by (direction, policy, local_name, local_ip, proto, dst_port, service, sig) '
                              f'(sum_over_time({ip_flows} | unwrap count [$__range]))')],
                        "What this address tried (or what tried to reach it), which device was on the other end "
                        "and which layer blocked it.",
                        rename={"direction": "Direction", "policy": "Layer", "local_name": "Our device",
                                "local_ip": "Device IP", "proto": "Proto", "dst_port": "Port", "service": "Service",
                                "sig": "IPS signature", "Value": "Attempts"},
                        order=["direction", "policy", "local_name", "local_ip", "proto", "dst_port", "service",
                               "sig", "Value"],
                        links=[("local_ip", DEVICE_LINK, "Investigate device")])),
             (10, table("GEOGRAPHY & NETWORK",
                        [loki(f'sum by (remote_country, remote_lat, remote_lon) (count_over_time({ip_flows} '
                              '[$__range]))', "A"),
                         loki(f'sum by (country, asname, asnumber, iprange) (count_over_time({ip_decisions} '
                              '[$__range]))', "B")],
                        "Location from the local GeoLite2 database (UniFi) and CrowdSec's AS / range enrichment.",
                        rename={"remote_country": "Country (UniFi)", "remote_lat": "Lat", "remote_lon": "Lon",
                                "country": "Country (CrowdSec)", "asname": "AS name", "asnumber": "ASN",
                                "iprange": "Range", "Value #A": "Flows", "Value #B": "Decisions"},
                        merge=False, sort=None, cell_bar=False)))
    page.section("WEB EDGE (ENVOY & CROWDSEC)")
    page.row(10,
             (14, table("REQUESTS BY HOST & PATH",
                        [loki(f'topk(50, sum by (host, method, path, code) (count_over_time({ip_envoy} [$__range])))')],
                        "What it asked for and what it got. 2xx on admin, login or API paths is the thing to "
                        "chase.",
                        rename={"host": "Host", "method": "Method", "path": "Path", "code": "Status",
                                "Value": "Requests"},
                        order=["host", "method", "path", "code", "Value"],
                        extra_overrides=[{"matcher": {"id": "byName", "options": "Status"}, "properties": [
                            {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                            {"id": "mappings", "value": [{"type": "regex", "options": {
                                "pattern": "^2..$", "result": {"color": ORANGE}}}, {"type": "regex", "options": {
                                    "pattern": "^4..$", "result": {"color": GREEN}}}]}]}])),
             (10, table("CROWDSEC DECISIONS",
                        [loki(f'sum by (scenario, fqdn, method, status, uris, ua) (count_over_time({ip_decisions} '
                              '[$__range]))')],
                        "Why it was banned: scenario, targeted host, methods, statuses and sample URIs from the alert "
                        "(decisions made before the template upgrade lack the context columns).",
                        rename={"scenario": "Scenario", "fqdn": "Host", "method": "Methods", "status": "Statuses",
                                "uris": "Sample URIs", "ua": "User agent", "Value": "Decisions"},
                        order=["scenario", "fqdn", "status", "method", "uris", "ua", "Value"], cell_bar=False)))
    page.row(5,
             (24, table("USER AGENTS", [loki(f'topk(10, sum by (ua) (count_over_time({ip_envoy} [$__range])))')],
                        "User agents this address presented.", rename={"ua": "User agent", "Value": "Requests"},
                        order=["ua", "Value"])))
    page.row(10, (24, logs("RAW ACCESS LOG", loki(f'{ENVOY} |= `"downstream_remote_address":"${{ip}}:`',
                                                   instant=False),
                           "Original Envoy access-log lines for this address.")))
    return dashboard("security-ip", "Security IP Investigation",
                     "Everything one address did across UniFi, CrowdSec and Envoy, with reputation links.",
                     page.panels, [textbox("ip", "IP address", "Address to investigate (exact).")], NAV,
                     time_from="now-24h", refresh="")


# --------------------------------------------------------------------------- device investigation

def device_investigation():
    device_flows = f'{{job="unifi_flows"}} |= `"${{device}}"` | json | local_ip="${{device}}" or ' \
                   f'src_ip="${{device}}" or dst_ip="${{device}}"'
    page = Layout()
    page.row(3, (24, text(
        "# DEVICE INVESTIGATION · `${device}`\n"
        "What the gateway blocked to or from one inside address, and what it is in Kubernetes when it is a "
        "cluster address. Reviewed false positives show their registry id in *Reviewed as*.")))
    page.row(5,
             (8, table("KUBERNETES IDENTITY", [
                 prom('kube_service_status_load_balancer_ingress{ip="${device}"}', "A", fmt="table"),
                 prom('kube_pod_info{pod_ip="${device}", host_network="false"}', "B", fmt="table"),
                 prom('kube_node_info{internal_ip="${device}"}', "C", fmt="table")],
                 "LoadBalancer service, pod or node with this IP (kube-state-metrics, current).",
                 rename={"namespace": "Namespace", "service": "Service", "pod": "Pod", "node": "Node"},
                 order=["namespace", "service", "pod", "node"],
                 hide=["Value", "__name__", "instance", "job", "uid", "origin_prometheus", "host_ip", "pod_ip",
                       "created_by_kind", "created_by_name", "host_network", "priority_class", "ip", "internal_ip",
                       "kernel_version", "kubelet_version", "kubeproxy_version", "os_image", "provider_id",
                       "container_runtime_version", "pod_cidr", "system_uuid"],
                 sort=None, cell_bar=False)),
             (4, stat("BLOCKED ATTEMPTS", [loki(f'sum(sum_over_time({device_flows} | unwrap count [$__range]))')],
                      "Attempts to or from this device the gateway dropped.", ((None, BLUE),))),
             (4, stat("IPS HITS", [loki(f'sum(count_over_time({device_flows} | policy="signature" [$__range]))')],
                      "IPS signature blocks involving this device.", ((None, GREEN), (1, YELLOW)))),
             (4, stat("REMOTE PEERS", [loki(f'count(sum by (remote_ip) (count_over_time({device_flows} | '
                                            'remote_ip!="" [$__range])))')],
                      "Distinct internet addresses in its blocked flows.", ((None, PURPLE),))),
             (4, stat("NAMES SEEN", [loki(f'count(sum by (local_name) (count_over_time({device_flows} | '
                                          'local_ip="${device}" | local_name!="" [$__range])))')],
                      "Client names UniFi reported for this address (more than one = DHCP reuse).",
                      ((None, BLUE),))))
    page.row(8, (24, series("BLOCKED OVER TIME", [loki(f'sum by (policy, scope) (sum_over_time({device_flows} '
                                                       '| unwrap count [$__auto]))', instant=False,
                                                       legend="{{scope}} · {{policy}}")],
                            "Blocked attempts by layer and direction. Regular spikes = scheduled jobs; a new "
                            "steady stream = something changed.")))
    page.row(10,
             (12, table("IPS SIGNATURES", [loki(f'sum by (sig, sig_id, src_ip, dst_ip, dst_port, fp) '
                                                f'(count_over_time({device_flows} | policy="signature" [$__range]))')],
                        "Signatures involving this device with both ends. A suppression for the SID + port fixes "
                        "a false positive; add it to the registry once reviewed.",
                        rename={"sig": "Signature", "sig_id": "SID", "src_ip": "From", "dst_ip": "To",
                                "dst_port": "Port", "fp": "Reviewed as", "Value": "Flows"},
                        order=["sig", "src_ip", "dst_ip", "dst_port", "Value", "fp", "sig_id"],
                        links=[("src_ip", IP_LINK, "Investigate"), ("dst_ip", IP_LINK, "Investigate")])),
             (12, table("BLOCKED PEERS", [loki(f'topk(40, sum by (scope, policy, remote_ip, remote_country, '
                                               f'dst_domain, proto, dst_port) (sum_over_time({device_flows} | '
                                               'unwrap count [$__range])))')],
                        "Who it talked to (or who talked to it) when blocked. Internet peers link to IP "
                        "investigation.",
                        rename={"scope": "Scope", "policy": "Layer", "remote_ip": "Internet peer",
                                "remote_country": "CC", "dst_domain": "Domain", "proto": "Proto", "dst_port": "Port",
                                "Value": "Attempts"},
                        order=["scope", "policy", "remote_ip", "remote_country", "dst_domain", "proto", "dst_port",
                               "Value"],
                        links=[("remote_ip", IP_LINK, "Investigate")])))
    page.row(10, (24, logs("RAW FLOW RECORDS", loki(device_flows, instant=False),
                           "Normalized UniFi flow records (expand a line for every field).")))
    return dashboard("security-device", "Security Device Investigation",
                     "Blocked traffic to and from one inside address, its signatures, peers and Kubernetes identity.",
                     page.panels, [textbox("device", "Device IP", "Inside address to investigate (exact).")], NAV,
                     time_from="now-7d", refresh="")


DASHBOARDS = {
    "security-threat-command.json": threat_command,
    "security-ip.json": ip_investigation,
    "security-device.json": device_investigation,
}


def render():
    return {name: json.dumps(build(), indent=2, ensure_ascii=False) + "\n" for name, build in DASHBOARDS.items()}


if __name__ == "__main__":
    for name, content in render().items():
        (OUT / name).write_text(content)
        print(f"wrote {OUT / name}")
