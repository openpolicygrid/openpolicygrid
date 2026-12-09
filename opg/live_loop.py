"""Run a trusted local policy against the loopback live room."""

from contextlib import contextmanager
from dataclasses import dataclass
from threading import Event
from time import monotonic, sleep
from typing import Callable
from urllib.parse import urlsplit

from .client import LiveClient, LiveClientError, RoomProtocolError, RoomStopping, RoomTransportError, TickRejected
from .room_status import fetch_room_status


@dataclass(frozen=True)
class LiveLoopStats:
    """Client-side counts; acknowledgments do not establish application."""

    reason: str
    elapsed_seconds: float
    observations: int = 0
    absent_observations: int = 0
    duplicate_observations: int = 0
    decisions: int = 0
    withheld: int = 0
    discarded: int = 0
    accepted: int = 0
    rejected: int = 0


@dataclass(frozen=True)
class PairedLiveLoopStats(LiveLoopStats):
    """Keep the staging handshake separate from regular action counters."""

    staging_observations: int = 0
    ready_acknowledged: bool = False
    release_observed: bool = False


class TrialStartError(LiveClientError):
    """An explicitly opted-in trial was not able to start."""


class _StartedRoomStopError(LiveClientError):
    """Private context for verifying a lost live session, never a cleanup error."""

    def __init__(self, actor_id, observed_tick, observed_pose, stats):
        super().__init__("Started policy reached a possible room stop")
        self.actor_id = actor_id
        self.observed_tick = observed_tick
        self.observed_pose = observed_pose
        self.stats = stats


@contextmanager
def _joined(client, invite):
    if invite is None:
        with client as actor:
            yield actor
        return
    client.join(invite=invite)
    del invite
    try:
        yield client
    except BaseException as exc:
        client.__exit__(type(exc), exc, exc.__traceback__)
        raise
    else:
        client.__exit__(None, None, None)


def run_live_policy(
    role: str,
    policy: Callable[[dict], dict | None],
    *,
    seconds: float = 30.0,
    lead_ticks: int = 2,
    poll_interval: float = 0.025,
    timeout: float = 2.0,
    url: str = "http://127.0.0.1:8765",
    stop_event: Event | None = None,
    paired_start: bool = False,
    invite: str | None = None,
    _bind_room_stop: bool = False,
) -> LiveLoopStats:
    """Claim one policy role and call ``policy`` once per observed ready tick.

    Return an action dict to schedule it, or None to intentionally withhold
    a submission. The room decides the result of missing commands. The
    deadline and stop event are cooperative, not a timeout on Python code.
    After a confirmed join, cleanup attempts role release on exit. A lost
    join reply leaves no token for release; an admitted role then needs
    the running room's lease expiry. Callback, transport and lease errors
    propagate; only explicit tick rejections recover on a newer observation.
    With paired_start, the duration also includes the time spent staging.
    The same callback provides the explicit first action from a tick-zero
    observation. Withholding that action fails rather than implying consent.
    """
    if not callable(policy):
        raise TypeError("Policy must be a callable")
    if type(seconds) not in (int, float) or not 0 < seconds <= 3600:
        raise ValueError("Duration must be greater than 0 and at most 3600 seconds")
    if type(lead_ticks) is not int or not 1 <= lead_ticks <= 6:
        raise ValueError("Lead must be an integer from 1 to 6 ticks")
    if type(poll_interval) not in (int, float) or not 0 < poll_interval <= 1:
        raise ValueError("Poll interval must be greater than 0 and at most 1 second")
    if stop_event is not None and not isinstance(stop_event, Event):
        raise TypeError("Stop event must be a threading.Event or None")

    if type(paired_start) is not bool:
        raise ValueError("paired_start must be a boolean")
    if type(_bind_room_stop) is not bool or (_bind_room_stop and not paired_start):
        raise ValueError("Room stop binding requires paired start")

    client = LiveClient(role, url=url, timeout=timeout)
    started = monotonic()
    deadline = started + seconds
    counts = dict(observations=0, absent_observations=0, duplicate_observations=0,
                  decisions=0, withheld=0, discarded=0, accepted=0, rejected=0)
    last_observed = last_decided = -1

    def stopping():
        if stop_event is not None and stop_event.is_set():
            return "stop_requested"
        if monotonic() >= deadline:
            return "deadline"
        return None

    stage = dict(staging_observations=0, ready_acknowledged=False, release_observed=False)

    def result(reason):
        if paired_start:
            return PairedLiveLoopStats(reason, monotonic() - started, **counts, **stage)
        return LiveLoopStats(reason, monotonic() - started, **counts)

    def pause():
        delay = min(poll_interval, max(0.0, deadline - monotonic()))
        if stop_event is not None:
            stop_event.wait(delay)
        elif delay:
            sleep(delay)

    def stage_stop():
        reason = stopping()
        if reason == "deadline":
            raise TrialStartError("Timed out waiting for the paired trial to start")
        return reason

    stop_binding = None

    def running_http(call, *args, **kwargs):
        try:
            return call(*args, **kwargs)
        except (RoomTransportError, RoomStopping):
            if stop_binding is not None:
                raise _StartedRoomStopError(*stop_binding, result("room_stop_unverified")) from None
            raise

    reason = stopping()
    if reason is not None:
        return result(reason)

    if paired_start:
        state = client.trial_status()
        if state["mode"] != "paired-start" or state["phase"] != "staging":
            raise TrialStartError("Expected a paired-start room still staging at tick zero")

    # After confirmed join, the context attempts release even on interruption
    # or policy bugs. A rejected or lost reply is never retried for that tick.
    with _joined(client, invite) as actor:
        del invite
        if paired_start:
            port = urlsplit(url).port or 80  # LiveClient already verified the literal origin.
            while (reason := stage_stop()) is None:
                state = actor.trial_status()
                if state["phase"] == "running" and stage["ready_acknowledged"]:
                    stage["release_observed"] = True
                    break
                if state["mode"] != "paired-start" or state["phase"] != "staging":
                    raise TrialStartError("The paired room is no longer staging")
                if stage["ready_acknowledged"] and not state["ready"][role]:
                    raise TrialStartError("Pair changed while staging; explicitly start a new run")
                # The room slots cover peers outside scoped pose visibility.
                # Never request /world or use status as a source of peer state.
                if not stage["ready_acknowledged"]:
                    slots = fetch_room_status(port=port, timeout=min(timeout, 10))["slots"]
                obs = actor.observe()
                obs.pop("observation_receipt", None)
                stage["staging_observations"] += 1
                if (reason := stage_stop()) is not None:
                    return result(reason)
                if (not stage["ready_acknowledged"] and obs["ego"] is not None
                        and obs["tick"] == 0
                        and all(slot["state"] == "active" for slot in slots.values())):
                    action = policy(obs)
                    if action is None:
                        raise TrialStartError("Policy withheld its first action; nothing was staged")
                    if (reason := stage_stop()) is not None:
                        return result(reason)
                    actor.ready(action)
                    stage["ready_acknowledged"] = True
                pause()
            else:
                return result(reason)

        while (reason := stopping()) is None:
            obs = running_http(actor.observe) if _bind_room_stop else actor.observe()
            receipt = obs.pop("observation_receipt", None)
            counts["observations"] += 1
            tick = obs["tick"]  # Keep scheduling independent of callback mutations.
            if tick < last_observed:
                raise RoomProtocolError("Room observation tick moved backwards")
            last_observed = tick
            if _bind_room_stop:
                ego = obs["ego"]
                # Retain only the latest own pose, independent of callback
                # mutations. Neither registration token nor invite is kept.
                stop_binding = ((actor.actor_id, tick, tuple(ego.get(key) for key in ("x", "y", "yaw", "speed")))
                                if tick > 0 and ego is not None else None)
            if (reason := stopping()) is not None:
                break
            if obs["ego"] is None:
                counts["absent_observations"] += 1
            elif tick == last_decided:
                counts["duplicate_observations"] += 1
            else:
                last_decided = tick
                counts["decisions"] += 1
                action = policy(obs)
                if action is None:
                    counts["withheld"] += 1
                elif (reason := stopping()) is not None:
                    counts["discarded"] += 1
                    break
                else:
                    try:
                        metadata = {} if receipt is None else {"observation_receipt": receipt}
                        if _bind_room_stop:
                            running_http(actor.submit, action, tick=tick + lead_ticks,
                                         source_observation_tick=tick, **metadata)
                        else:
                            actor.submit(action, tick=tick + lead_ticks, source_observation_tick=tick, **metadata)
                    except TickRejected:
                        counts["rejected"] += 1
                    else:
                        counts["accepted"] += 1

            pause()

    return result(reason)
