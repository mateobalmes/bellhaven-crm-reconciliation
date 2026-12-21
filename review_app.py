"""Local review queue: a human approves or rejects every proposed change.

Nothing writes to the CRM without an Approve click here. In dry-run mode
the intended API calls are shown but nothing is written and no decision
is persisted, so rehearsing cannot consume the real queue. Demo mode
uses its own fixture store. Binds to 127.0.0.1 only.
"""
import html
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

from bellhaven.crm import CrmClient, CrmError, DryRunClient
from bellhaven.proposals import ProposalStore, apply_proposal

CSS = """
body{font-family:-apple-system,Segoe UI,sans-serif;max-width:900px;margin:24px auto;
padding:0 16px;color:#222;background:#faf7f0}
.banner{padding:10px 14px;border-radius:6px;font-weight:600;margin-bottom:16px}
.dry{background:#fff3cd}.live{background:#f8d7da}
.card{background:#fff;border:1px solid #ddd;border-radius:8px;padding:16px 20px;margin:14px 0}
.type{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#2E5D50;font-weight:700}
.conf{float:right;color:#666} ul{margin:8px 0} table{border-collapse:collapse;margin:8px 0}
td{border:1px solid #e3e3e3;padding:4px 10px;font-size:14px} td:first-child{font-weight:600}
button{padding:8px 22px;border:0;border-radius:6px;cursor:pointer;font-size:15px}
.approve{background:#2E5D50;color:#fff}.reject{background:#eee;margin-left:8px}
.result{color:#2E5D50}.error{color:#b00020;white-space:pre-wrap}
"""


def _esc(value):
    return html.escape(str(value))


def _card(proposal, actionable=True):
    changes = "".join(
        f"<tr><td>{_esc(k)}</td><td>{_esc(json.dumps(v) if isinstance(v, list) else v)}</td></tr>"
        for k, v in proposal["changes"].items())
    evidence = "".join(f"<li>{_esc(e)}</li>" for e in proposal["evidence"])
    loc = proposal.get("location") or {}
    loc_line = (f"<div>Website: {_esc(loc.get('name',''))} — "
                f"{_esc(loc.get('street',''))}, {_esc(loc.get('city',''))}, "
                f"{_esc(loc.get('state',''))} {_esc(loc.get('zip',''))}</div>"
                if loc else "")
    snap = proposal.get("account_snapshot") or {}
    snap_line = (f"<div>CRM: {_esc(snap.get('name',''))} "
                 f"(id {_esc(proposal['account_id'])}, parent "
                 f"{_esc(snap.get('parent_id') or '(none)')}, status "
                 f"{_esc(snap.get('status',''))}, revenue "
                 f"${snap.get('lifetime_revenue',0):,.2f}, AR "
                 f"${snap.get('outstanding_ar',0):,.2f})</div>" if snap else "")
    buttons = ""
    if actionable:
        buttons = f"""
        <form method="post" action="/decide" style="display:inline">
          <input type="hidden" name="id" value="{_esc(proposal['id'])}">
          <button class="approve" name="decision" value="approve">Approve &amp; apply</button>
          <button class="reject" name="decision" value="reject">Reject</button>
        </form>"""
    result = (f"<div class='result'>{_esc(proposal.get('result',''))}</div>"
              if proposal.get("result") else "")
    return f"""<div class="card">
      <span class="conf">confidence {proposal['confidence']:.2f}</span>
      <div class="type">{_esc(proposal['type'].replace('_',' '))}</div>
      <h3>{_esc(proposal['title'])}</h3>{loc_line}{snap_line}
      <ul>{evidence}</ul><table>{changes}</table>{result}{buttons}</div>"""


def make_handler(store, client, dry_run, accounts_by_id):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body):
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            mode = ("DRY RUN — intended API calls are shown; nothing is "
                    "written to the CRM and no decision is saved, so the "
                    "queue stays pending for the live run." if dry_run else
                    "LIVE — Approve writes to your CRM sandbox immediately.")
            banner = f"<div class='banner {'dry' if dry_run else 'live'}'>{mode}</div>"
            pending = store.pending()
            body = (f"<html><head><title>Bellhaven review queue</title>"
                    f"<style>{CSS}</style></head><body>{banner}"
                    f"<h1>Review queue ({len(pending)} pending)</h1>"
                    + "".join(_card(p) for p in pending)
                    + f"<h2>Decided ({len(store.decided())})</h2>"
                    + "".join(_card(p, actionable=False) for p in store.decided())
                    + "</body></html>")
            self._send(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(length).decode())
            proposal = store.get(form.get("id", [""])[0])
            decision = form.get("decision", [""])[0]
            message = ""
            if proposal and proposal["status"] == "pending":
                if decision == "reject":
                    if dry_run:
                        message = (f"[dry-run] Would reject: {proposal['title']} "
                                   f"(not saved; still pending)")
                    else:
                        store.record_decision(proposal, "rejected",
                                              "Rejected by reviewer")
                        message = f"Rejected: {proposal['title']}"
                elif decision == "approve":
                    try:
                        result = apply_proposal(proposal, client, accounts_by_id)
                        if dry_run:
                            calls = "; ".join(f"{m} {json.dumps(b)}"
                                              for m, b in client.calls)
                            client.calls.clear()
                            result = (f"[dry-run] {result} | intended calls: "
                                      f"{calls} (not saved; still pending)")
                        else:
                            store.record_decision(proposal, "applied", result)
                        message = result
                    except (CrmError, Exception) as exc:  # stay pending, show error
                        message = f"ERROR applying '{proposal['title']}': {exc}"
            self._send(f"<html><head><style>{CSS}</style></head><body>"
                       f"<p>{_esc(message)}</p><p><a href='/'>Back to queue</a></p>"
                       f"</body></html>")

    return Handler


def serve(store, dry_run=False, port=8765, accounts=None):
    client = DryRunClient() if dry_run else CrmClient()
    accounts_by_id = {a["id"]: a for a in (accounts or [])}
    server = HTTPServer(("127.0.0.1", port),
                        make_handler(store, client, dry_run, accounts_by_id))
    print(f"Review queue at http://127.0.0.1:{port} "
          f"({'DRY RUN' if dry_run else 'LIVE'}). Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
