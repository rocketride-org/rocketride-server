"""
Mock langchain_aws.utils for llm_bedrock node testing.

The node builds its own boto3 clients with ``create_aws_client`` and hands them to every model object; the mock
model objects never call them, so a stand-in object per call is enough. No AWS call is made.
"""


class _MockClient:
    """A stand-in boto3 client: records what it was built for, and is never called."""

    def __init__(self, service_name, **kwargs):
        self.service_name = service_name
        self.region_name = kwargs.get('region_name')


def create_aws_client(service_name, **kwargs):
    """Return a stand-in client for ``service_name``; the real one would open a boto3 session."""
    return _MockClient(service_name, **kwargs)
