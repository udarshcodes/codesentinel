import json
from fastapi import APIRouter
import asyncio
from sse_starlette.sse import EventSourceResponse
from api.job_manager import JobManager

router = APIRouter()


# Local notifications are only latency hints. Other API processes and restarts
# cannot reliably publish to this process's in-memory queue.
_REPLAY_POLL_SECONDS = 1.0


async def event_generator(task_id: str, start_seq: int = None):
    q = JobManager.subscribe(task_id)
    last_sequence = start_seq if start_seq is not None else -1
    terminal = JobManager.TERMINAL_STATES

    try:
        while True:
            events = await asyncio.to_thread(JobManager.get_events, task_id, since_sequence=last_sequence)
            if events:
                # Authorized publication retry can reopen NEEDS_REVIEW. Do
                # not replay a superseded terminal event to a live dashboard.
                latest_active = max((e["sequence"] for e in events
                                     if e["status"] not in terminal), default=-1)
                for evt in events:
                    if evt["sequence"] <= last_sequence:
                        continue
                    last_sequence = evt["sequence"]
                    if evt["status"] in terminal and last_sequence < latest_active:
                        continue
                    evt_data = evt["data"].copy() if isinstance(evt["data"], dict) else {}
                    evt_data.update(sequence=last_sequence, timestamp=evt["timestamp"], status=evt["status"])
                    yield {"id": str(last_sequence), "event": evt["event"], "data": json.dumps(evt_data)}
                if events[-1]["status"] in terminal:
                    return
                continue

            # A reconnect at the terminal cursor should not wait forever.
            # The cursor and state are read together; if the DB has advanced,
            # fetch the missing events before considering the stream complete.
            job = await asyncio.to_thread(JobManager.get_job, task_id)
            if not job or (job["status"] in terminal and job["last_sequence"] <= last_sequence):
                return

            try:
                await asyncio.wait_for(q.get(), timeout=_REPLAY_POLL_SECONDS)
            except asyncio.TimeoutError:
                pass
    finally:
        # Covers replay cancellation, exceptions and normal live completion.
        JobManager.unsubscribe(task_id, q)


from fastapi import APIRouter, Header

@router.get("/v1/stream")
@router.get("/stream")
async def stream_pipeline(
    task_id: str = None, 
    capability: str = None,
    last_event_id: str = None,
    last_event_id_header: str = Header(None, alias="Last-Event-ID")
):
    if not task_id:
        return {"error": "Missing task_id"}
        
    if not capability or not JobManager.validate_sse_capability(capability, task_id):
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail="Invalid or expired SSE capability")

    # Replay Protocol: Last-Event-ID header takes precedence, fallback to query param
    resolved_last_id = last_event_id_header or last_event_id
    
    start_seq = None
    if resolved_last_id and resolved_last_id.lstrip('-').isdigit():
        start_seq = int(resolved_last_id)

    return EventSourceResponse(event_generator(task_id, start_seq), ping=15)
