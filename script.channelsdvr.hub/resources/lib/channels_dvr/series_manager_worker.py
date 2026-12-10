"""One FIFO slot and one review, worker-confined HTTP/SQLite, signal-only close."""
import threading
import time

from .newbuild_compatibility import profile_binding
from .series_http import SeriesHTTP
from .series_manager_models import ManagerView, ManagerError, need, rule_rows
from .series_manager_store import SeriesManagerStore
from .series_manager_commands import SeriesManagerCommands
from .control_lifetime import ControlWorkerTicket
from .pass_write_permissions import SERIES_WRITES, pass_allowed


class SeriesManagerWorker:
    def __init__(self, config, profile, *, client_factory=SeriesHTTP, store_factory=SeriesManagerStore, write_allowed=None):
        self.config = config
        self._profile = profile  # Already translated own add-on profile, not a host path default.
        self._client_factory, self._store_factory = client_factory, store_factory
        self._condition = threading.Condition()
        self._closed = self._busy = False
        self._intent: tuple[str, dict] | None = None
        self._result: ManagerView | None = None
        self._thread: threading.Thread | None = None
        self._ticket = ControlWorkerTicket()
        self._write_allowed = write_allowed

    def __repr__(self):
        return 'SeriesManagerWorker(private=True)'

    def submit(self, operation, **values):
        if self._profile is None:
            if operation != 'browse' or values:
                return False
        elif operation not in {'list', 'status', 'details', 'prepare', 'abort', 'scope_preview', 'create', 'adopt',
                             'refresh_consent', 'rename', 'padding', 'pause', 'resume', 'remove', 'scope', 'team_search', 'prepare_scoped'}:
            return False
        with self._condition:
            # An unread result retains the sole slot; no dropped review/result.
            if (self._closed or self._busy or self._result is not None
                    or (operation in SERIES_WRITES and not pass_allowed(self._write_allowed, SERIES_WRITES[operation]))):
                return False
            self._intent, self._busy = (operation, values), True
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='channels-series', daemon=True)
                self._thread.start()
            self._condition.notify_all()
            return True

    def poll(self):
        with self._condition:
            result, self._result = self._result, None
            return None if self._closed else result

    def close(self):
        with self._condition:
            self._closed = True
            if self._thread is None:
                self._ticket.finish()
            self._condition.notify_all()  # No join, SQL or HTTP on owner.

    def _admit_dispatch(self, operation):
        with self._condition:
            return not self._closed and pass_allowed(self._write_allowed, SERIES_WRITES[operation])

    @property
    def finished(self):
        """Owner observation after close; never wait for the thread."""
        return self._thread is None or not self._thread.is_alive()

    def _run(self):
        store = None
        commands = None
        failed = False
        operation = None
        if self._profile is not None:
            try:
                binding = profile_binding(self.config.origin, self.config.namespace, self.config.expected_version)
                store = self._store_factory(self._profile, binding)
                store.open()
                commands = SeriesManagerCommands(self.config, store, self._client_factory,
                                                 admit_dispatch=lambda: self._admit_dispatch(operation))
            except Exception:
                failed = True
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or self._intent is not None)
                    if self._closed:
                        return  # A queued unstarted command has no dispatch authority.
                    intent, self._intent = self._intent, None
                assert intent is not None
                operation, values = intent
                executing = False
                try:
                    if operation == 'browse':
                        result = self._browse()
                    elif failed or commands is None:
                        raise ManagerError('storage')
                    elif operation in {'list', 'status', 'details', 'prepare', 'abort', 'scope_preview', 'team_search', 'prepare_scoped'}:
                        result = getattr(commands, operation)(**values)
                    else:
                        need(pass_allowed(self._write_allowed, SERIES_WRITES[operation]), 'dvr_operation_disabled')
                        executing = True
                        result = commands.execute(operation, **values)
                except Exception as error:
                    code = error.code if isinstance(error, ManagerError) else 'schema'
                    # finish() changes the in-memory root before saving, so the
                    # durable burn may still exist even if root['pending'] is None.
                    if executing and commands is not None and commands.dispatch_possible:
                        code = 'pending'
                    elif store is not None and store.root.get('pending') is not None and code != 'storage':
                        pending = store.root['history'][store.root['pending']]
                        if pending['dispatched']:
                            code = 'pending'  # Never claim "no change sent" after dispatch.
                    result = ManagerView(operation, error=code)
                # Mutations have fully persisted BEFORE generation/close is considered.
                with self._condition:
                    self._busy = False
                    if not self._closed:
                        self._result = result
        finally:
            try:
                if store is not None:
                    store.close()  # Leaves unknown intent intact; no backend Exit cleanup.
            finally:
                self._ticket.finish()

    def _browse(self):
        # A separate no-profile lane: no operation store, status challenge,
        # reconciliation, review token or mutation authority from browsing.
        client = self._client_factory(self.config)
        actual = client.verify_status()
        with self._condition:
            need(not self._closed, 'closed')
        rows = rule_rows(client.rules())
        with self._condition:
            need(not self._closed, 'closed')
        need(client.verify_status() == actual, 'source')
        return ManagerView('browse', rows=rows, observed_at=int(time.time()), browse_version=actual)
