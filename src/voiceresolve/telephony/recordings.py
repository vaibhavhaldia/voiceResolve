"""Consent-bound private stereo RTP media and retention enforcement."""

from hashlib import sha256
import io
import os
from time import monotonic
from uuid import uuid4
import wave

import numpy as np

from ..contracts import Audio

RATE=8000
MAX_RECORD_SECONDS=180
MAX_RETENTION_DAYS=30
_META=("tenant_id,call_id,consented_by,consent_source,consented_at,expires_at,"
       "retention_days,state,frames,pcm_sha256,recorded_at,revoked_at")


class RecordingBuffer:
    """Bounded in-memory caller/assistant tracks on a common media timeline."""

    def __init__(self,max_seconds,clock=monotonic):
        if not 1<=max_seconds<=MAX_RECORD_SECONDS:
            raise ValueError("Invalid recording duration limit")
        self.clock=clock
        self.max_frames=max_seconds*RATE
        self.started=None
        self.enabled=True
        self.tracks=[bytearray(),bytearray()]

    def start(self):
        if self.enabled and self.started is None:
            self.started=self.clock()

    def capture(self,channel,pcm):
        if not self.enabled or self.started is None or not pcm:
            return
        if channel not in (0,1) or len(pcm)%2:
            raise ValueError("Invalid recording frame")
        track=self.tracks[channel]
        offset=max(len(track)//2,int(max(0,self.clock()-self.started)*RATE))
        if offset>=self.max_frames:
            return
        track.extend(bytes((offset-len(track)//2)*2))
        track.extend(pcm[:(self.max_frames-offset)*2])

    def revoke(self):
        self.enabled=False
        self.tracks=[bytearray(),bytearray()]

    def audio(self):
        if not self.enabled:
            return None
        frames=max(len(track)//2 for track in self.tracks)
        if not frames:
            return None
        stereo=np.zeros((frames,2),dtype="<i2")
        for channel,track in enumerate(self.tracks):
            stereo[:len(track)//2,channel]=np.frombuffer(track,dtype="<i2")
        return Audio(stereo.tobytes(),RATE,2)


def _event(repo,call_id,event):
    repo._conn.execute("""INSERT INTO voice_business.telephony_recording_events
                         (tenant_id,call_id,event_id,principal_id,event) VALUES (%s,%s,%s,%s,%s)""",
                       (repo.actor.tenant_id,call_id,uuid4(),repo.actor.principal_id,event))


def grant(repo,call_id,retention_days):
    from ..business.service import BusinessError
    from .calls import authorize
    authorize(repo)
    if type(retention_days) is not int or not 1<=retention_days<=MAX_RETENTION_DAYS:
        raise BusinessError(422,"invalid_recording_retention")
    repo._conn.execute(
        """INSERT INTO voice_business.telephony_recordings
           (tenant_id,call_id,consented_by,consent_source,retention_days,state,expires_at)
           VALUES (%s,%s,%s,'explicit_local_simulation',%s,'pending',
                   clock_timestamp()+%s*interval '1 day')""",
        (repo.actor.tenant_id,call_id,repo.actor.principal_id,retention_days,retention_days),
    )
    _event(repo,call_id,"consented")


def _parse_id(call_id):
    from uuid import UUID
    from ..business.service import BusinessError
    try:
        return UUID(str(call_id))
    except ValueError:
        raise BusinessError(404,"recording_not_found") from None


def allowed(repo,call_id):
    from .calls import authorize
    authorize(repo)
    return bool(repo._conn.execute(
        """SELECT 1 FROM voice_business.telephony_recordings WHERE tenant_id=%s AND call_id=%s
           AND state='pending' AND expires_at>clock_timestamp()""",
        (repo.actor.tenant_id,_parse_id(call_id)),
    ).fetchone())


def save(repo,call_id,audio):
    from .calls import authorize,load_call,TERMINAL
    from ..business.service import BusinessError
    authorize(repo)
    if (audio.sample_rate!=RATE or audio.channels!=2 or not 0<audio.duration_seconds<=MAX_RECORD_SECONDS):
        raise BusinessError(422,"invalid_recording_media")
    call=load_call(repo._conn,repo.actor.tenant_id,call_id)
    if call["status"] not in TERMINAL or audio.duration_seconds>call["max_seconds"]:
        raise BusinessError(409,"recording_call_active_or_invalid")
    row=repo._conn.execute(
        f"""UPDATE voice_business.telephony_recordings SET state='available',pcm=%s,frames=%s,
            pcm_sha256=%s,recorded_at=clock_timestamp()
            WHERE tenant_id=%s AND call_id=%s AND state='pending' AND expires_at>clock_timestamp()
            RETURNING {_META}""",
        (audio.pcm,len(audio.pcm)//4,sha256(audio.pcm).hexdigest(),repo.actor.tenant_id,call["call_id"]),
    ).fetchone()
    if row:
        _event(repo,call["call_id"],"stored")
    return row


def metadata(repo,call_id):
    from .calls import authorize
    from ..business.service import BusinessError
    authorize(repo)
    row=repo._conn.execute(
        f"""SELECT {_META}, (expires_at>clock_timestamp()) AS within_retention
            FROM voice_business.telephony_recordings WHERE tenant_id=%s AND call_id=%s""",
        (repo.actor.tenant_id,_parse_id(call_id)),
    ).fetchone()
    if row is None:
        raise BusinessError(404,"recording_not_found")
    return _format_metadata(row)


def _format_metadata(row):
    row["playable"]=row["state"]=="available" and row["within_retention"]
    row.update(sample_rate=RATE,channels=2,duration_seconds=(row["frames"] or 0)/RATE)
    return row


def list_admin_recordings(repo, *, limit, offset):
    repo.settings()
    tenant = repo.actor.tenant_id
    rows = repo._conn.execute(
        f"""SELECT {_META}, (expires_at>clock_timestamp()) AS within_retention
            FROM voice_business.telephony_recordings WHERE tenant_id=%s
            ORDER BY consented_at DESC,call_id DESC LIMIT %s OFFSET %s""",
        (tenant, limit, offset),
    ).fetchall()
    counts = repo._conn.execute(
        """SELECT count(*) AS total, count(*) FILTER (WHERE state='available' AND expires_at>clock_timestamp()) AS playable
           FROM voice_business.telephony_recordings WHERE tenant_id=%s""", (tenant,),
    ).fetchone()
    return {"items": [_format_metadata(row) for row in rows], **counts}


def retrieve(repo,call_id):
    from .calls import authorize
    from ..business.service import BusinessError
    authorize(repo)
    row=repo._conn.execute(
        """SELECT pcm,pcm_sha256 FROM voice_business.telephony_recordings WHERE tenant_id=%s AND call_id=%s
           AND state='available' AND expires_at>clock_timestamp() FOR UPDATE""",
        (repo.actor.tenant_id,_parse_id(call_id)),
    ).fetchone()
    if row is None:
        raise BusinessError(404,"recording_unavailable")
    pcm=bytes(row["pcm"])
    if sha256(pcm).hexdigest()!=row["pcm_sha256"]:
        raise BusinessError(503,"recording_integrity_failed")
    _event(repo,_parse_id(call_id),"accessed")
    return Audio(pcm,RATE,2)


def revoke(repo,call_id):
    from .calls import authorize
    authorize(repo)
    call_id=_parse_id(call_id)
    row=repo._conn.execute(
        f"""UPDATE voice_business.telephony_recordings SET state='revoked',pcm=NULL,revoked_at=clock_timestamp()
            WHERE tenant_id=%s AND call_id=%s AND state<>'revoked' RETURNING {_META}""",
        (repo.actor.tenant_id,call_id),
    ).fetchone()
    if row:
        _event(repo,call_id,"revoked")
    return {**metadata(repo,call_id),"applied":row is not None}


def purge(repo):
    from ..business.service import BusinessError
    if repo.actor.role!="tenant_admin":
        raise BusinessError(403,"recording_purge_forbidden")
    rows=repo._conn.execute(
        """UPDATE voice_business.telephony_recordings SET pcm=NULL,state='expired'
           WHERE tenant_id=%s AND expires_at<=clock_timestamp() AND state IN ('pending','available')
           RETURNING call_id""",(repo.actor.tenant_id,),
    ).fetchall()
    for row in rows:
        _event(repo,row["call_id"],"expired")
    return {"expired":len(rows)}


def wav_bytes(audio):
    stream=io.BytesIO()
    with wave.open(stream,"wb") as wav:
        wav.setnchannels(audio.channels)
        wav.setsampwidth(2)
        wav.setframerate(audio.sample_rate)
        wav.writeframes(audio.pcm)
    return stream.getvalue()


def write_private(path,audio):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(wav_bytes(audio))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
