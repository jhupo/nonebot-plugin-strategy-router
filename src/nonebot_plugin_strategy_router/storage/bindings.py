from contextlib import asynccontextmanager
from uuid import uuid4

from sqlalchemy import select

from .models import RouteBinding, RouteGroup


async def bindings(db, namespace, subjects):
    query = select(RouteBinding).where(RouteBinding.namespace == namespace, RouteBinding.subject.in_(subjects))
    return {row.subject: row for row in await db.scalars(query)}


async def groups(db, namespace, names=None):
    query = select(RouteGroup).where(RouteGroup.namespace == namespace)
    if names is not None:
        query = query.where(RouteGroup.name.in_(names))
    return {row.name: row for row in await db.scalars(query.order_by(RouteGroup.name))}


@asynccontextmanager
async def edit(store, namespace):
    await store.ensure(namespace)
    async with store.tx() as db:
        await store.lock(db, namespace)
        yield db


async def save_group(db, namespace, name, keys, mode, expected):
    current = await db.get(RouteGroup, (namespace, name))
    if expected is not None and (current.revision if current else "") != expected:
        raise ValueError("Group has changed")
    if current and current.mode != mode:
        raise ValueError("Group mode is immutable")
    if not current or current.routes != keys:
        await db.merge(RouteGroup(namespace=namespace, name=name, mode=mode, routes=keys, revision=uuid4().hex))


async def save_binding(db, row):
    current = await db.get(RouteBinding, (row.namespace, row.subject))
    row.generation = (
        current.generation
        if current and row.groups and current.groups == row.groups and current.conversation == row.conversation
        else uuid4().hex
    )
    row.revision = uuid4().hex
    await db.merge(row)
