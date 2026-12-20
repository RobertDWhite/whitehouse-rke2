// Hookshot generic-webhook transformation function for GitHub repository
// webhooks. Replaces the maubot GitHub plugin (xyz.maubot.github).
//
// Install: hookshot/mkgithub.sh writes this file into the "github" hook's
// state event in the GitHub room, then points every repo's webhook at it.
// Re-run it after editing this file.
//
// Hookshot only passes the request body to the transform, not the
// X-GitHub-Event header, so the event type is inferred from the payload shape.
// Anything not recognised (check runs, workflow runs, statuses, ...) is
// dropped, as are noisy actions (label churn, PR edits, same-repo syncs).
// Runs in QuickJS with a 500 ms limit: keep it plain ES2020, no imports.

result = (() => {
  const skip = { version: "v2", empty: true };
  const d = data || {};
  const repo = d.repository;
  if (!repo) return skip;

  const esc = (s) => String(s ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
  const a = (href, text) => `<a href="${esc(href)}">${esc(text)}</a>`;
  const who = (u) => (u && (u.login || u.name)) || "someone";
  const userA = (u) => (u && u.html_url) ? a(u.html_url, who(u)) : esc(who(u));
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const refName = (r) => String(r || "").replace(/^refs\/(heads|tags)\//, "");
  const refType = (r) => String(r || "").startsWith("refs/tags/") ? "tag" : "branch";

  // Bodies: strip HTML comments (PR templates, Renovate metadata), cap length.
  const BODY_MAX = 500;
  const body = (s) => {
    let t = String(s || "").replace(/<!--[\s\S]*?-->/g, "").trim();
    if (!t) return null;
    if (t.length > BODY_MAX) t = t.slice(0, BODY_MAX).trimEnd() + "…";
    return t;
  };
  const quote = (t) => t
    ? { plain: "\n" + t.split("\n").map((l) => "> " + l).join("\n"),
        html: `<blockquote>${esc(t).replace(/\n/g, "<br/>")}</blockquote>` }
    : { plain: "", html: "" };

  const prefixP = `[${repo.full_name}] ${who(d.sender)}`;
  const prefixH = `<strong>[${a(repo.html_url, repo.full_name)}]</strong> ${userA(d.sender)}`;
  const out = (plain, html, extra) => ({
    version: "v2",
    msgtype: "m.notice",
    plain: `${prefixP} ${plain}${extra ? extra.plain : ""}`,
    html: `${prefixH} ${html}${extra ? extra.html : ""}`,
  });
  const item = (x, isPR) => {
    const kind = isPR || x.pull_request ? "pull request" : "issue";
    return {
      p: `${kind} #${x.number}: ${x.title} (${x.html_url})`,
      h: `${a(x.html_url, `${kind} #${x.number}`)}: ${esc(x.title)}`,
    };
  };
  const action = d.action;

  // ping: sent once when the webhook is created
  if (d.zen !== undefined && d.hook_id !== undefined) return skip;

  // push
  if (d.ref !== undefined && Array.isArray(d.commits) && d.before !== undefined) {
    const name = refName(d.ref);
    if (d.deleted) return out(`deleted ${refType(d.ref)} ${name}`, `deleted ${refType(d.ref)} <code>${esc(name)}</code>`);
    const commits = d.commits.filter((c) => c.distinct !== false);
    if (!commits.length) {
      return d.created
        ? out(`created ${refType(d.ref)} ${name}`, `created ${refType(d.ref)} <code>${esc(name)}</code>`)
        : skip;
    }
    const verb = d.forced ? "force-pushed" : "pushed";
    const count = plural(commits.length, commits.length === d.commits.length ? "commit" : "new commit");
    const created = d.created ? ` (new ${refType(d.ref)})` : "";
    const lines = commits.slice(0, 10).map((c) => {
      const msg = String(c.message || "").split("\n")[0];
      const by = c.author && c.author.username && d.sender && c.author.username !== d.sender.login
        ? ` by ${c.author.username}` : "";
      return { p: `- ${c.id.slice(0, 8)} ${msg}${by}`, h: `<li><code>${a(c.url, c.id.slice(0, 8))}</code> ${esc(msg)}${esc(by)}</li>` };
    });
    if (commits.length > 10) lines.push({ p: `- …and ${commits.length - 10} more`, h: `<li>…and ${commits.length - 10} more</li>` });
    return out(
      `${verb} ${count} to ${name}${created}${lines.length ? ":" : ""}`,
      `${verb} ${a(d.compare, count)} to <code>${esc(name)}</code>${created}${lines.length ? ":" : ""}`,
      lines.length ? { plain: "\n" + lines.map((l) => l.p).join("\n"), html: `<ul>${lines.map((l) => l.h).join("")}</ul>` } : null,
    );
  }

  // pull_request_review_comment: inline review comments are too chatty
  if (d.pull_request && d.comment) return skip;

  // pull_request_review
  if (d.pull_request && d.review) {
    if (action !== "submitted") return skip;
    const st = String(d.review.state || "").toLowerCase();
    const verb = { approved: "approved", changes_requested: "requested changes on", commented: "reviewed" }[st] || "reviewed";
    const b = body(d.review.body);
    if (st === "commented" && !b) return skip;
    const it = item(d.pull_request, true);
    return out(`${verb} ${it.p}`, `${a(d.review.html_url, verb)} ${it.h}`, quote(b));
  }

  // pull_request
  if (d.pull_request) {
    const pr = d.pull_request;
    const it = item(pr, true);
    switch (action) {
      case "opened": {
        const verb = pr.draft ? "drafted" : "opened";
        return out(`${verb} ${it.p}`, `${verb} ${it.h}`, quote(body(pr.body)));
      }
      case "closed":
        return pr.merged
          ? out(`merged ${it.p}`, `${a(`${repo.html_url}/commit/${pr.merge_commit_sha}`, "merged")} ${it.h}`)
          : out(`closed ${it.p}`, `closed ${it.h}`);
      case "reopened":
      case "converted_to_draft":
        return out(`${action.replace(/_/g, " ")} ${it.p}`, `${esc(action.replace(/_/g, " "))} ${it.h}`);
      case "ready_for_review":
        return out(`marked ${it.p} as ready for review`, `marked ${it.h} as ready for review`);
      case "review_requested": {
        const r = d.requested_reviewer || d.requested_team;
        if (!r) return skip;
        const self = d.sender && r.login === d.sender.login;
        return self
          ? out(`self-requested a review for ${it.p}`, `self-requested a review for ${it.h}`)
          : out(`requested a review from ${who(r)} for ${it.p}`, `requested a review from ${userA(r)} for ${it.h}`);
      }
      case "synchronize":
        // only pushes from forks; same-repo pushes already show up as push events
        if (pr.head && pr.base && pr.head.repo && pr.base.repo && pr.head.repo.id === pr.base.repo.id) return skip;
        return out(`pushed to ${it.p}`, `pushed to ${it.h}`);
      default:
        return skip;
    }
  }

  // issue_comment (issues and PR conversation comments)
  if (d.issue && d.comment) {
    if (action !== "created") return skip;
    const it = item(d.issue);
    return out(`commented on ${it.p}`, `${a(d.comment.html_url, "commented")} on ${it.h}:`, quote(body(d.comment.body)));
  }

  // issues
  if (d.issue) {
    const it = item(d.issue);
    switch (action) {
      case "opened":
        return out(`opened ${it.p}`, `opened ${it.h}`, quote(body(d.issue.body)));
      case "closed":
      case "reopened":
      case "deleted":
      case "transferred":
      case "pinned":
        return out(`${action} ${it.p}`, `${esc(action)} ${it.h}`);
      case "assigned":
      case "unassigned":
        return out(`${action} ${who(d.assignee)} ${action === "assigned" ? "to" : "from"} ${it.p}`,
          `${esc(action)} ${userA(d.assignee)} ${action === "assigned" ? "to" : "from"} ${it.h}`);
      case "milestoned":
      case "demilestoned": {
        const m = d.milestone || {};
        const to = action === "milestoned" ? "to" : "from";
        return out(`${action === "milestoned" ? "added" : "removed"} ${it.p} ${to} milestone ${m.title}`,
          `${action === "milestoned" ? "added" : "removed"} ${it.h} ${to} milestone ${a(m.html_url, m.title)}`);
      }
      default:
        return skip;
    }
  }

  // release
  if (d.release) {
    if (action !== "published") return skip;
    const r = d.release;
    const label = r.name && r.name !== r.tag_name ? `${r.tag_name}: ${r.name}` : r.tag_name;
    return out(`published ${label} (${r.html_url})`, `published ${a(r.html_url, label)}`);
  }

  // fork
  if (d.forkee) return out(`forked the repo into ${d.forkee.full_name}`, `forked the repo into ${a(d.forkee.html_url, d.forkee.full_name)}`);

  // star
  if (d.starred_at !== undefined) return out(`${action === "deleted" ? "unstarred" : "starred"} the repo`, `${action === "deleted" ? "unstarred" : "starred"} the repo`);

  // gollum (wiki)
  if (Array.isArray(d.pages)) {
    if (!d.pages.length) return skip;
    const ps = d.pages.map((p) => ({ p: `${p.action} ${p.title}`, h: `${esc(p.action)} ${a(p.html_url, p.title)}` }));
    return out(`${ps.map((x) => x.p).join(", ")} on the wiki`, `${ps.map((x) => x.h).join(", ")} on the wiki`);
  }

  // meta: this webhook was deleted
  if (d.hook && d.hook_id !== undefined) {
    return action === "deleted" ? out("deleted the GitHub webhook", "deleted the GitHub webhook") : skip;
  }

  // repository (visibility, rename, transfer, archive)
  const repoActions = ["publicized", "privatized", "renamed", "transferred", "archived", "unarchived", "deleted"];
  if (repoActions.includes(action) && Object.keys(d).every((k) => ["action", "repository", "sender", "changes", "organization", "installation", "enterprise"].includes(k))) {
    if (action === "publicized") return out("made the repo public", "made the repo public");
    if (action === "privatized") return out("made the repo private", "made the repo private");
    if (action === "renamed") {
      const from = d.changes && d.changes.repository && d.changes.repository.name && d.changes.repository.name.from;
      return out(`renamed the repo from ${from} to ${repo.name}`, `renamed the repo from ${esc(from)} to ${esc(repo.name)}`);
    }
    return out(`${action} the repo`, `${esc(action)} the repo`);
  }

  return skip;
})();
