import json


def main(context):
    """Minimal test — just log and respond."""
    context.log("Hello from minimal test function")
    context.res.send(
        json.dumps({"status": "ok", "message": "Hello World"}),
        200,
        {"Content-Type": "application/json"},
    )
