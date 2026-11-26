"""Sync equivalents: native calls complete before passing their result here."""


def complete(result):
    return result


def acquire(result, cleanup):
    return result
