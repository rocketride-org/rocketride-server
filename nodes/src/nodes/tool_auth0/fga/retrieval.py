"""Filter trusted candidate records before constructing an LLM request.

This is an application helper, not a registered pipeline node. The caller must
pass the identity produced from the actual incoming credential and must keep
candidate records inside its trusted boundary. Freshness of source permissions
and the FGA store is a separate responsibility of the application.
"""


def authorized_candidates(identity, candidates, client, *, relation='can_view'):
    """Return authorized records; abort the whole operation on any check error.

    Each candidate is a pair of (FGA resource ID, opaque record). The supplied
    identity must already be verified. The return value is never safe to share
    if the caller cannot establish the freshness of its permission state.
    """
    subject = getattr(identity, 'subject', None)
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError('A verified identity is required.')
    allowed = []
    for resource, record in candidates:
        if client.check(subject='user:' + subject, relation=relation, resource=resource) is True:
            allowed.append(record)
    return allowed
