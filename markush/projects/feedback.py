from fastapi import Depends, HTTPException

from markush import contracts as c
from markush.storage import audit, now, uid

LIMIT = 200
WINDOW_SECONDS = 60
BURST = 5


def install_feedback(api, store, current):
    @api.post("/api/feedback", status_code=201)
    def submit_feedback(body: c.FeedbackNote, user=Depends(current)):
        with store.connection(write=True) as db:
            recent = db.execute("SELECT COUNT(*) FROM feedback WHERE user_id=? AND created>?",
                                (user["id"], now() - WINDOW_SECONDS)).fetchone()[0]
            if recent >= BURST:
                raise HTTPException(429, "提交太频繁，请稍后再试。")
            identifier = uid()
            db.execute("INSERT INTO feedback(id,user_id,text,page,created) VALUES(?,?,?,?,?)",
                       (identifier, user["id"], body.text, body.page, now()))
            audit(db, None, user["id"], "feedback.submit", identifier)
        return {"id": identifier}

    @api.get("/api/feedback")
    def list_feedback(user=Depends(current)):
        with store.connection() as db:
            rows = db.execute(
                """SELECT f.id,f.text,f.page,f.created,u.username FROM feedback f
                   JOIN users u ON u.id=f.user_id JOIN users actor ON actor.id=?
                   WHERE actor.admin OR f.user_id=actor.id
                   ORDER BY f.created DESC,f.rowid DESC LIMIT ?""",
                (user["id"], LIMIT)).fetchall()
        return [dict(row) for row in rows]
