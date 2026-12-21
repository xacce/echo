bump: minor
A script instance without max_parallel has no parallel limit; an explicit max_parallel still caps calls to it, and model instances keep the default of 1.
