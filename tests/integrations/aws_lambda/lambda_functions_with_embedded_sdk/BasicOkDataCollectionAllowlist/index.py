import os

import bugtracking
from bugtracking.integrations.aws_lambda import AwsLambdaIntegration

bugtracking.init(
    dsn=os.environ.get("SENTRY_DSN"),
    traces_sample_rate=1.0,
    integrations=[AwsLambdaIntegration()],
    data_collection={
        "http_headers": {
            "request": {
                "mode": "allowlist",
                # "authorization" is allowlisted on purpose to show that an
                # allowlist entry cannot override the built-in sensitive
                # denylist.
                "terms": ["user-agent", "x-allow-me", "authorization"],
            }
        }
    },
)


def handler(event, context):
    return {"event": event}
