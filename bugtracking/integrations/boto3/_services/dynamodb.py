from typing import TYPE_CHECKING

from bugtracking.integrations.boto3._services.base import _ServiceExtension
from bugtracking.integrations.boto3._utils import _get_aws_arn_attributes
from bugtracking.utils import capture_internal_exceptions

if TYPE_CHECKING:
    from typing import Any

    from bugtracking._types import Attributes
    from bugtracking.integrations.boto3._context import AwsCallContext
    from bugtracking.traces import Span


class _DynamoDBExtension(_ServiceExtension):
    def get_request_attributes(self, ctx: "AwsCallContext") -> "Attributes":
        attributes: "Attributes" = {}
        with capture_internal_exceptions():
            attributes.update(
                _get_aws_arn_attributes(
                    (
                        ctx.params.get("ResourceArn"),
                        ctx.params.get("TableArn"),
                        ctx.params.get("TableName"),
                    ),
                    ("dynamodb",),
                )
            )
        return attributes

    def on_success_response(
        self, ctx: "AwsCallContext", response: "Any", span: "Span"
    ) -> None:
        span.end()
