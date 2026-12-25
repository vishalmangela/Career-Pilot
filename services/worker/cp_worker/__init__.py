"""CareerPilot worker: durable scheduling and event delivery on Temporal.

The domain functions in ``cp_api`` are idempotent and keep their own ledgers (outbox claims, effect ledger,
submission attempts). Temporal adds what a process cannot give itself: timers and schedules that survive
restarts, retries with backoff, and exactly one dispatcher per installation.
"""

TASK_QUEUE_DEFAULT = "careerpilot-main"
