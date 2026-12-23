import os
import time

import bugtracking
from bugtracking.integrations.aws_lambda import AwsLambdaIntegration

bugtracking.init(
    dsn=os.environ.get("SENTRY_DSN"),
    traces_sample_rate=1.0,
    integrations=[AwsLambdaIntegration(timeout_warning=True)],
)


def handler(event, context):
    bugtracking.set_tag("custom_tag", "custom_value")
    time.sleep(15)
    return {
        "event": event,
    }
