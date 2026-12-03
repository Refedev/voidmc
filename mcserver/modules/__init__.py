"""Scoped, opt-in module subscriptions and explicit resource teardown."""
import asyncio


class ModuleContext:
    __slots__ = ('server', '_subscriptions', '_closed', '_cleanups', '_async_cleanups', '_close_waiter','_closing_task')

    def __init__(self, server):
        self.server = server
        self._subscriptions = []
        self._closed = False
        self._cleanups = []
        self._async_cleanups = []
        self._close_waiter = None
        self._closing_task = None

    def on(self, event_type, callback, *, priority=0):
        if self._closed:
            raise RuntimeError('Module has been uninstalled')
        unsubscribe = self.server.events.on(event_type, callback,priority=priority)
        self._subscriptions.append(unsubscribe)
        return unsubscribe

    def provide(self, key, service):
        """Register a named service on the server and automatically remove it on teardown."""
        if self._closed:
            raise RuntimeError('Module has been uninstalled')
        services = getattr(self.server, '_services', None)
        if services is None:
            services = self.server._services = {}
        if key in services:
            raise ValueError(f'service {key!r} is already registered')
        services[key] = service

        def remove():
            current = getattr(self.server, '_services', None)
            if current is not None and current.get(key) is service:
                current.pop(key, None)
                if not current:
                    del self.server._services

        self.add_cleanup(remove)
        return service

    def add_cleanup(self, callback):
        """A synchronous release action; setup itself must stay synchronous."""
        if self._closed:
            raise RuntimeError('Module has been uninstalled')
        self._cleanups.append(callback)

    def add_action_guard(self,callback):
        """Add a cheap synchronous predicate checked at gameplay commit points."""
        if self._closed:raise RuntimeError('Module has been uninstalled')
        guards=getattr(self.server,'_action_guards',None)
        if guards is None:guards=self.server._action_guards=[]
        entry=lambda player:callback(player)
        guards.append(entry)
        def remove():
            if entry in guards:guards.remove(entry)
            if not guards and getattr(self.server,'_action_guards',None) is guards:
                del self.server._action_guards
        self.add_cleanup(remove)
        return remove

    def add_async_cleanup(self, callback):
        """Register an awaitable release action and return its removal function."""
        if self._closed:
            raise RuntimeError('Module has been uninstalled')
        def entry():
            return callback()
        self._async_cleanups.append(entry)
        def remove():
            if entry in self._async_cleanups:
                self._async_cleanups.remove(entry)
        return remove

    def _unsubscribe(self):
        self._closed = True
        for unsubscribe in reversed(self._subscriptions):
            unsubscribe()
        self._subscriptions.clear()

    def _release_sync(self):
        error = None
        for callback in reversed(self._cleanups):
            try:
                callback()
            except Exception as exc:
                if error is None:
                    error = exc
        self._cleanups.clear()
        if self in self.server._modules:
            self.server._modules.remove(self)
        if error is not None:
            raise error

    def _rollback(self):
        # setup() cannot acquire asynchronous resources; these callbacks describe
        # resources acquired by later events, which never ran on failed setup.
        self._async_cleanups.clear()
        self.uninstall()

    def uninstall(self):
        if self._closed:
            return
        if self._async_cleanups:
            raise RuntimeError('This module requires await handle.aclose() to remove live client state')
        self._unsubscribe()
        self._release_sync()

    async def aclose(self):
        """Unsubscribe, complete network teardown inline, then release local state."""
        if self._closed:
            if self._close_waiter is not None and self._closing_task is not asyncio.current_task():
                await asyncio.shield(self._close_waiter)
            return
        waiter = self._close_waiter = asyncio.get_running_loop().create_future()
        self._closing_task=asyncio.current_task()
        self._unsubscribe()
        error = None
        try:
            for callback in reversed(tuple(self._async_cleanups)):
                if callback not in self._async_cleanups:
                    continue
                try:
                    await callback()
                except Exception as exc:
                    if error is None:
                        error = exc
        finally:
            self._async_cleanups.clear()
            try:
                self._release_sync()
            finally:
                waiter.set_result(None)
                self._close_waiter = None
                self._closing_task = None
        if error is not None:
            raise error
