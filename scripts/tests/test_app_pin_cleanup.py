"""Run the workflow's actual GitHub Script against a fixture API."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("event", ["workflow_dispatch", "pull_request_target"])
def test_app_pin_cleanup(event):
    workflow = yaml.safe_load((ROOT / ".github/workflows/app-pin-cleanup.yaml").read_text())
    script = workflow["jobs"]["cleanup"]["steps"][0]["with"]["script"]
    harness = """
const assert = require("node:assert/strict");
const fullName = "example/home";
const eventName = process.argv[1];
const dryRun = eventName === "workflow_dispatch";
const context = {
  eventName,
  repo: { owner: "example", repo: "home" },
  payload: { repository: { full_name: fullName }, inputs: { pull_request: "20" }, pull_request: { number: 20 } },
};
function pin(number, options = {}) {
  return {
    number,
    state: "open",
    user: { login: "pin-producer" },
    head: { repo: { full_name: fullName }, ref: "chore/pin-turvis-abcdef0" },
    base: { ref: "main" },
    labels: [{ name: "app-pin" }],
    ...options,
  };
}
const listed = [
  pin(20), pin(21), pin(2),
  ...["hold", "blocked", "needs-tor"].map((name, index) =>
    pin(3 + index, { labels: [{ name: "app-pin" }, { name }] })),
  pin(6, { labels: [] }),
  pin(7, { user: { login: "renovate[bot]" } }),
  pin(8, { head: { repo: { full_name: fullName }, ref: "chore/pin-afterword-abcdef0" } }),
  pin(9, { head: { repo: { full_name: "fork/home" }, ref: "chore/pin-turvis-abcdef0" } }),
  pin(10, { draft: true }),
  pin(11),
];
const current = new Map(listed.map((pr) => [pr.number, pr]));
current.set(11, pin(11, { labels: [{ name: "app-pin" }, { name: "hold" }] }));

const updates = [];
const comments = [];
const logs = [];
const core = { info: (message) => logs.push(message) };
const github = {
  paginate: async () => listed,
  rest: {
    pulls: {
      get: async ({ pull_number }) => ({ data: current.get(pull_number) }),
      update: async ({ pull_number, state }) => updates.push([pull_number, state]),
    },
    issues: { createComment: async ({ issue_number, body }) => comments.push([issue_number, body]) },
  },
};

(async () => {
  await new (Object.getPrototypeOf(async function () {}).constructor)(
    "github", "context", "core", SCRIPT
  )(github, context, core);

  if (dryRun) {
    assert.deepEqual(updates, []);
    assert.deepEqual(comments, []);
    assert.deepEqual(logs, [
      "Would close #20: superseded by #21 (turvis).",
      "Would close #2: superseded by #21 (turvis).",
    ]);
  } else {
    assert.deepEqual(updates, [[20, "closed"], [2, "closed"]]);
    const message = "Closed because the turvis image pin was superseded by #21.";
    assert.deepEqual(comments, [[20, message], [2, message]]);
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(
        ["node", "-e", harness.replace("SCRIPT", json.dumps(script)), event],
        check=True,
    )
