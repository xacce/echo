bump: minor

tasks 19, matt-flow 30: a sync goes through the merge script too. It merges dev into the chain's branch and its tasks' branches by merge-dev's rules (`mattflow.merge`), commits and refreshes the installed echo copy; all merged, the sync is done without an agent (its finish runs the tests and pushes as before). What is left, or a sync its finish sends back, goes to an agent sync task it spawns (tier from the files left), which takes the folders as they are; the chain waits for that one (`tasks spawn` moves a chain's sync to the new task). Nothing to do on upgrade.
