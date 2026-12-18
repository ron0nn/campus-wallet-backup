# Final assessment work log

Bergeldi Aron • CSS4004 • 18 December 2026 • UTC+05:00

The project builds on Kazi Golam Rabbany’s course tutorial, Part C, and the Endterm repository. The student supplied the assignment, the existing project and the Windows environment. Codex adapted the code, ran the experiments on this machine and prepared the evidence and presentation. The individual walkthrough and code changes during the viva are the student's responsibility.

| Time | Work and evidence |
| --- | --- |
| 20:02 | Commits 899d3b1 and 5356e76 record independent Final volumes, cluster startup, transaction retries, same-key response handling and the concurrent spending test. |
| 20:06 | Commit b33994c adds the defense steps, audit and request timestamps. The clean final-release checkout reused the Final rehearsal volumes. See checkout.txt and deployment.txt. |
| 20:06–20:08 | The transfer, replay, race and recovery ran against the tagged code. Eight tests passed. Pay.txt, Repeat.txt, Race.txt, Receipt.txt, Lose.txt, Restore.txt and Test.txt contain the results. |
| 20:08 | The second worker reclaimed the interrupted job. Lease.txt contains the ownership change and attempt count. |
| 20:09–20:10 | A five-client workload overlapped a yb2 stop. The original dashboard capture finished before the table loaded. Another yb2 stop produced the second screenshot. Compare one-node-leaders.txt with ui-replay.txt. |
| 20:11–20:12 | After recovery the two-node outage returned 503. SQL found zero rows for the key. Compare pre-quorum-audit.txt and post-quorum-audit.txt. |
| 20:12–20:14 | Each of three load levels sent 50 requests. The next level waited for verified receipt counts to catch up. The JSONL files end with the measured summary. |
| 20:14–20:15 | After down and redeployment, the catalogue, account totals and downloaded receipt bytes matched. See object-hashes.txt and the before/after files. |

The final-release tag identifies the tested executable revision. Later commits on main archive the measured results and submission files. The report and slides cite the tested revision, so packaging the measurements does not change the code under test.
