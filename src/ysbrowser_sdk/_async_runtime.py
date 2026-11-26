"""Cancellation-aware ownership transfer for native resources."""
import asyncio


async def _settle(operation):
    task = asyncio.ensure_future(operation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
        except BaseException:
            break
    return task.result(), cancelled


async def complete(operation):
    """Finish cleanup despite repeated caller cancellation, then propagate it."""
    result, cancelled = await _settle(operation)
    if cancelled:
        raise asyncio.CancelledError()
    return result


async def acquire(operation, cleanup):
    """Never abandon a resource whose creation has reached the native driver."""
    result, cancelled = await _settle(operation)
    if cancelled:
        await complete(cleanup(result))
        raise asyncio.CancelledError()
    return result
