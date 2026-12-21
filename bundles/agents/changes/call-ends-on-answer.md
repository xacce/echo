bump: patch
Calls are one-shot: claude runs disallow tools that defer work to later in the same process
(ScheduleWakeup, CronCreate, CronDelete, Monitor, RemoteTrigger). When any CLI has written its final
event and lingers, the supervisor gives it 60 seconds to exit, then stops it, keeps its answer as the
result and journals lingered_after_answer.
