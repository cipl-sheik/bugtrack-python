import os

import bugtracking
from bugtracking.integrations.aws_lambda import AwsLambdaIntegration

bugtracking.init(
    dsn=os.environ.get("SENTRY_DSN"),
    traces_sample_rate=1.0,
    integrations=[AwsLambdaIntegration()],
)


def handler(event, context):
    return {"event": event}
