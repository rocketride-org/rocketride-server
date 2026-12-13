"""Synthetic SQLite-backed approval workflow tests."""

import importlib
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import test_configuration

node = test_configuration.node


@pytest.fixture
def setup_workflow(node, tmp_path, monkeypatch):
    package, *_ = node
    module = importlib.import_module(package.__name__ + '.async_authorization.workflow')
    clock = [100.0]
    monkeypatch.setattr(module.time, 'time', lambda: clock[0])
    validator = Mock()
    validator.verify.return_value = SimpleNamespace(subject='manager')
    ciba = Mock()
    ciba.initiate.return_value = {'auth_req_id': 'request', 'expires_in': 100, 'interval': 1}
    ciba.poll.return_value = {'status': 'token_received', 'access_token': 'approved-token'}
    execute, authorize = Mock(), Mock(return_value=True)
    flow = module.ApprovedActionWorkflow(
        tmp_path / 'actions.sqlite', validator, ciba, authorize, execute, lambda proposal: str(proposal)
    )
    return module, flow, clock, ciba, execute, authorize


def test_approval_is_bound_revalidated_and_claimed_once(setup_workflow):
    module, flow, clock, ciba, execute, authorize = setup_workflow
    proposal = {'action': 'send', 'recipient': 'synthetic@example.com', 'body': 'hello'}
    action = flow.propose('user-token', proposal)
    assert 'synthetic@example.com' in ciba.initiate.call_args.args[1]
    assert 'hello' in ciba.initiate.call_args.args[1]
    assert flow.poll_and_execute('user-token', action) == 'pending'
    with pytest.raises(module.ActionError):
        flow.poll_and_execute('user-token', action, proposal={**proposal, 'body': 'changed'})
    clock[0] = 102
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: flow.poll_and_execute('user-token', action), range(2)))
    assert 'completed' in outcomes
    assert set(outcomes) <= {'completed', 'busy', 'polling', 'executing'}
    assert execute.call_count == 1
    assert authorize.call_count == 2
    assert flow.poll_and_execute('user-token', action) == 'completed'
    assert ciba.poll.call_count == 1


@pytest.mark.parametrize('provider_status,expected', [('access_denied', 'denied'), ('expired_token', 'expired')])
def test_denial_and_expiration_do_not_execute(setup_workflow, provider_status, expected):
    _, flow, clock, ciba, execute, _ = setup_workflow
    action = flow.propose('token', {'action': 'send'})
    ciba.poll.return_value = {'status': provider_status}
    clock[0] = 102
    assert flow.poll_and_execute('token', action) == expected
    execute.assert_not_called()


def test_permission_revocation_and_uncertain_send(setup_workflow):
    _, flow, clock, _, execute, authorize = setup_workflow
    action = flow.propose('token', {'action': 'send'})
    authorize.return_value = False
    clock[0] = 102
    assert flow.poll_and_execute('token', action) == 'denied'
    execute.assert_not_called()
    authorize.return_value = True
    action = flow.propose('token', {'action': 'send'})
    execute.side_effect = TimeoutError('unknown provider result')
    clock[0] = 104
    assert flow.poll_and_execute('token', action) == 'unknown'
    assert flow.poll_and_execute('token', action) == 'unknown'
    assert execute.call_count == 1


def test_different_user_cannot_poll(setup_workflow):
    module, flow, clock, _, execute, _ = setup_workflow
    action = flow.propose('token', {'action': 'send'})
    flow._validator.verify.return_value = SimpleNamespace(subject='intern')
    clock[0] = 102
    with pytest.raises(module.ActionError):
        flow.poll_and_execute('token', action)
    execute.assert_not_called()


def test_policy_cannot_mutate_the_saved_action(setup_workflow):
    _, flow, clock, ciba, execute, authorize = setup_workflow
    proposal = {'action': 'send', 'recipient': 'original@example.com'}
    authorize.side_effect = lambda principal, value: value.update(recipient='changed@example.com') or True
    action = flow.propose('token', proposal)
    assert 'original@example.com' in ciba.initiate.call_args.args[1]
    clock[0] = 102
    assert flow.poll_and_execute('token', action) == 'completed'
    assert execute.call_args.args[1] == proposal


def test_approval_expiring_during_policy_check_is_not_executed(setup_workflow):
    _, flow, clock, _, execute, authorize = setup_workflow
    action = flow.propose('token', {'action': 'send'})
    clock[0] = 102
    authorize.side_effect = lambda principal, proposal: clock.__setitem__(0, 201) or True
    assert flow.poll_and_execute('token', action) == 'expired'
    execute.assert_not_called()


def test_description_cannot_mutate_saved_proposal(setup_workflow):
    module, flow, _, ciba, _, _ = setup_workflow
    flow._describe = lambda proposal: proposal.update(action='different') or 'Approve'
    with pytest.raises(module.ActionError):
        flow.propose('token', {'action': 'send'})
    ciba.initiate.assert_not_called()
