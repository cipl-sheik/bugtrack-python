import os

import bugtracking
from bugtracking.integrations.aws_lambda import AwsLambdaIntegration

bugtracking.init(
    dsn=os.environ.get("SENTRY_DSN"),
    traces_sample_rate=None,  # this is the default, just added for clarity
    integrations=[AwsLambdaIntegration()],
)


def handler(event, context):
    raise Exception("Oh!")
