# Dashboard GPU queue

Use **Enqueue** next to **Start run** to save a task with the selected workspace and local model settings. The queue accepts only local jobs; disable Cloud Codex, GitHub publishing, and public GitHub search before adding one. Use **GPU queue** in the sidebar to see, cancel, or reorder waiting jobs. **Resume queue** starts dispatching one job at a time, never bypassing the GPU lock. **Pause queue** holds waiting jobs without cancelling work already started.

Emergency STOP pauses both execution and dispatch. Clearing STOP does not resume the queue. Restarting the dashboard also pauses the queue. If the dashboard exited while dispatching an item and cannot verify its outcome, the item is marked interrupted rather than being launched twice. Check Recent runs or the repository worktree before intentionally resubmitting it.
