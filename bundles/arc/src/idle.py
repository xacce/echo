"""The agent of an arc task (the runner's script backend): nothing to do, the request is done and the finish hands its
results to the callback. Prints what it was given (the request's summary) into the run's log."""
import sys

if __name__ == "__main__":
    sys.stdout.write(sys.stdin.read())
