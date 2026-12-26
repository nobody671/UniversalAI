"""Child process for test_task_store. Effects are markers on a pipe only."""
import os
from pathlib import Path
import sys

from permission_gate import Gate
from task_executor import Executor, State, Synthetic, Task
from task_store import Checkpoints
from test_task_executor import Registry, command, fixture, plan


def main():
    path, point = Path(sys.argv[1]), sys.argv[2]

    def crash(stage):
        if point == stage:
            os._exit(37)

    class Probe(Checkpoints):
        def save(self, steps, progress, **options):
            super().save(steps, progress, **options)
            if progress.state == State.RUNNING:
                crash("intent")
            if progress.state == State.VERIFYING:
                crash("verified")
            if progress.state == State.READY and progress.completed:
                crash("between")
            if progress.state == State.COMPLETED:
                crash("complete")

    def effect(args):
        crash("invoke")
        print("effect", flush=True)
        crash("effect")
        return {"ok": True}

    def verify(args, result):
        crash("verify")
        return result.ok

    spec = fixture()
    gate = Gate(Registry([spec]))
    gate.level(3)
    gate.register("root", str(path.parent), "directory")
    task = Task("p", "chat", "goal", ("local",))
    job = Executor(gate,(Synthetic(spec,effect,verify),),task,
                   plan(command(value="a"),command(value="b")),store=Probe(path))
    print(task.id,flush=True)
    job.run(1)
    for i in range(2):
        token = gate.pending[task.id][0]
        if not i:
            print(token,flush=True)
        gate.decide(token,True)
        crash("approved")
        job.run(1)


if __name__ == "__main__":
    main()
