bump: patch
tests-repair api 4. When `sweep_tasks_per_day` is reached, red tests wait together and sweeps continue on schedule. One repair task takes the waiting tests when quota frees. `tests-repair sweep` and the pipeline card show how many tests wait and until when. A sweep held by the previous version resumes automatically.
