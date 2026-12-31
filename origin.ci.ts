import { origin } from "@origin/ci";

const platform = { cpu: 4, memory: "8Gi" };

export default origin((ctx) => ({
  on: { pull_request: true, push: { branches: ["main"] } },
  // Every push to main finishes: each run reports on its own commits.
  concurrency: { group: "main", cancelInProgress: false },
  jobs: {
    commits: {
      env: { BEFORE: ctx.beforeCommit ?? "" },
      steps: [
        "scripts/setup.sh",
        'python3 scripts/commit_lint.py --range "$(scripts/ci_range.sh)"',
        'scripts/check_commits.sh "$(scripts/ci_range.sh)"',
      ],
      timeout: "15m",
    },
    // The same script the merge queue runs, on the exact commit under test.
    check: { platform, steps: ["scripts/setup.sh", "scripts/check.sh"], timeout: "30m" },
    bench: {
      platform,
      env: { BEFORE: ctx.beforeCommit ?? "" },
      steps: [
        "scripts/setup.sh",
        "conformance/setup.sh",
        [
          'range=$(scripts/ci_range.sh)',
          'git worktree add -q --detach /tmp/before "${range%%..*}"',
          "(cd /tmp/before && blood build)",
          "blood build",
          "python3 bench/run.py --against /tmp/before/deepagents",
        ].join("\n"),
      ],
      timeout: "20m",
    },
  },
}));
