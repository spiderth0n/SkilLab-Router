"""Run with:  python examples/quickstart.py   (offline; set SKILLAB_ROUTER_PROVIDER for a real model)."""

from skillab_router import Router

router = Router()
res = router.route("Write a cold email to a new sales lead")
print(res.status, res.skill["id"])
print("Say:", res.speech)
print("Next:", res.next_options)

follow = router.route("make it shorter", session_id=res.session_id)
print(follow.status, follow.skill["id"])
