"""Anonymous references, evidence labels and opt-in task context."""

from ...batch import BatchAttachment, BatchCandidate, BatchMessage, BatchRequest
from ...storage.batch import referenced_task
from ..context import project as task_state
from ..scope import digest, message_id


async def candidate(entry, actor, c, group):
    access = entry.access
    private = access.policy.batch == "actor" and not access.policy.shared
    option = c.option(group, shared=True).model_dump()
    history = ()
    if c.task and private and access.store.config.strategy_router_history_turns:
        state = await task_state(access.store, entry.request, c)
        option.update(summary=state.summary)
        history = state.history
    return BatchCandidate(
        actor=actor,
        batch=c.binding.spec.batch and c.binding.with_context,
        status=c.task.status if c.task else None,
        history=history,
        **option,
    )


async def prior_reply(entry):
    source = entry.access.source
    mid = entry.request.reply_id
    key = digest(source.namespace, source.thread, source.actor, "id", mid)
    task = await referenced_task(entry.access.store, entry.turn, key, mid)
    return next((k for k, c in entry.options.items() if c.task and c.task.id == task), None)


async def project(items, fetched):
    actors, keys, routes, choices = {}, {}, {}, {}
    sources = {f"m{i}": e for i, e in enumerate(items, 1)}
    messages = []
    labels = []
    attachment_count = 0
    refs = {}
    albums = {}
    for mid, e in sources.items():
        actor = actors.setdefault(e.turn.actor, f"u{len(actors) + 1}")
        available = e.options.values()
        e.options = {}
        for c in available:
            key = keys.setdefault((actor, c.reference), f"c{len(keys) + 1}")
            e.options[key] = c
            spec = c.binding.spec
            group = routes.setdefault(spec.route_id, f"g{len(routes) + 1}")
            if key not in choices:
                choices[key] = await candidate(e, actor, c, group)
        pixels = len(fetched.get(e, ()))
        attachments = []
        for a in e.request.attachments:
            attachment_count += 1
            tag = f"a{attachment_count}"
            attachments.append(BatchAttachment(id=tag, kind=a.kind))
            if a.kind == "image" and pixels:
                pixels -= 1
                labels.append(f"{mid}/{tag}")
        reply = refs.get((actor, e.request.reply_id))
        prior = await prior_reply(e) if not reply and e.request.reply_id else None
        album = e.album
        native = message_id(e.access.bot, e.request.event)
        if native is not None:
            refs[actor, str(native)] = mid
        messages.append(
            BatchMessage(
                id=mid,
                actor=actor,
                text=e.request.text,
                offset_ms=max(0, round((e.start - items[0].start) * 1000)),
                attachments=tuple(attachments),
                options=tuple(e.options),
                reply_to=reply,
                reply_to_candidate=prior,
                media_group=albums.setdefault(album, f"p{len(albums) + 1}") if album is not None else None,
            )
        )
    images = [img for e in items for img in fetched.get(e, ())]
    req = BatchRequest(
        messages=tuple(messages),
        candidates=choices,
        images=tuple((label, *img) for label, img in zip(labels, images, strict=True)),
    )
    return req, sources
