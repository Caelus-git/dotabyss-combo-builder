"""The native simulator as detect/s7/engine.py's BACKEND (S7_KO.md, 「Rust 연결 자리」).

The engine imports this module when ABYSS_NATIVE names the folder and calls `attach` at its end, in every process alike.
A build or simulator that was not accepted raises native.Unported there, one Korean line.

Account, switches and the HP line come from the engine's current run at every call, so init_worker may change them.
Jobs of an OFF run and whatever the port refuses are fought by the engine's own Python functions. `fights` counts the
fights of ON runs in this process, `fallback` those of them that went back to Python, by reason. The engine adds up its workers.
"""
import native

HERE = native.HERE
FILES = (native.DLL, HERE/'native.py', HERE/'native_export.py', HERE/'engine_backend.py', native.BASELINE, native.ACCEPTED)


class Backend:
    def __init__(self, engine, threads=1, check=0, unchecked=False):
        """Raises native.Unported when this build was not accepted for the simulator that the engine imported."""
        self.e, self.threads, self.check = engine, threads, check
        self.native = native.Native(unchecked=unchecked)
        self.name = 'rust-'+native.build()
        self.files = tuple(str(f) for f in FILES if f.exists())
        self.runner = self.adapter = self.cfg = None
        self.fallback, self.fights = native.Counter(), 0  # ON fights only

    def current(self):
        """Runner of the engine's current run, None on the OFF path."""
        run = self.e._run
        if not run.on:
            return None
        adapter, cfg = self.e.adapter(), run.cfg
        if adapter is not self.adapter or cfg != self.cfg:
            self.adapter, self.cfg = adapter, cfg
            self.runner = native.Runner(adapter, self.native, self.threads, self.check, cfg)
            self.runner.fallback = self.fallback  # one count over all runs of this process
        return self.runner

    def generic_rows(self, job):
        """job: (team, basis, first seed, end seed). One row per seed, as engine.generic_rows."""
        r = self.current()
        if r is None:
            return self.e.generic_rows(job)
        self.fights += job[3]-job[2]
        return r.sample(job)

    def pattern_rows(self, job):
        """job: (team, basis, ((pattern, end, fight seed), ...)). As engine.pattern_rows; the seeds are final."""
        r = self.current()
        if r is None:
            return self.e.pattern_rows(job)
        self.fights += len(job[2])
        return r.boss_rows(job)

    def reference(self, kind, job):
        return self.e.reference_rows(kind, job)


def attach(engine):
    """engine.BACKEND for this process, once. Call it in the parent and in every worker (engine.init_worker)."""
    if engine.BACKEND is None:
        engine.BACKEND = Backend(engine)
