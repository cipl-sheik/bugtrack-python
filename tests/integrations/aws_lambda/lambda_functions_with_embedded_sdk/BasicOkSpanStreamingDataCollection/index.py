import os

import bugtracking
from bugtracking.integrations.aws_lambda import AwsLambdaIntegration

# the alias is only in the name to get a qualified invoked ARN.
os.environ["AWS_LAMBDA_FUNCTION_NAME"] = os.environ["AWS_LAMBDA_FUNCTION_NAME"].split(
    ":"
)[0]

bugtracking.init(
    dsn=os.environ.get("SENTRY_DSN"),
    traces_sample_rate=1.0,
    integrations=[AwsLambdaIntegration()],
    data_collection={
        "url_query_params": {
            "mode": "denylist",
            "terms": ["tracking"],
        }
    },
)


def handler(event, context):
    return {"event": event}
