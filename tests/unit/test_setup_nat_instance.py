"""Safety rules of the NAT gateway -> NAT instance switch (scripts/setup_nat_instance.py)."""

import io
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import setup_nat_instance as nat  # noqa: E402

GATEWAY = {"NatGatewayId": "nat-1", "NatGatewayAddresses": [{"AllocationId": "eipalloc-1"}]}
INSTANCE = {
    "InstanceId": "i-1",
    "State": {"Name": "running"},
    "NetworkInterfaces": [{"NetworkInterfaceId": "eni-1", "Groups": [{"GroupId": "sg-nat"}]}],
}
NEW = {**INSTANCE, "InstanceId": "i-new", "NetworkInterfaces": [{"NetworkInterfaceId": "eni-new"}]}


def _state(target: dict, gateway=GATEWAY, instance=INSTANCE) -> dict:
    routes = [{"DestinationCidrBlock": "10.0.0.0/16", "GatewayId": "local"}]
    routes.append({"DestinationCidrBlock": "0.0.0.0/0", **target})
    return {
        "vpc_id": "vpc-1",
        "subnet_id": "subnet-1",
        "lambda_sg_id": "sg-1",
        "route_table": {"RouteTableId": "rtb-1", "Routes": routes},
        "gateway": gateway,
        "instance": instance,
        "spare": None,
    }


VIA_GATEWAY = {"NatGatewayId": "nat-1"}
VIA_INSTANCE = {"NetworkInterfaceId": "eni-1", "InstanceId": "i-1"}


def _session(statuses, console=nat.READY_MARKER):
    clients = {name: MagicMock() for name in ("ec2", "lambda", "sns", "ssm", "cloudwatch", "events")}
    clients["ec2"].run_instances.return_value = {"Instances": [NEW]}
    clients["ec2"].get_console_output.return_value = {"Output": console}
    clients["lambda"].invoke.side_effect = [
        s if isinstance(s, Exception) else {"Payload": io.BytesIO(json.dumps({"statusCode": s}).encode())}
        for s in statuses
    ]
    session = MagicMock()
    session.client.side_effect = lambda name: clients[name]
    return session, clients["ec2"]


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(nat.time, "sleep", lambda _: None)


def test_switch_keeps_the_instance_route_when_the_test_passes():
    session, ec2 = _session([200, 200])
    nat.switch(session, _state(VIA_GATEWAY))
    ec2.replace_route.assert_called_once_with(
        RouteTableId="rtb-1", DestinationCidrBlock="0.0.0.0/0", NetworkInterfaceId="eni-1"
    )


@pytest.mark.parametrize("after", [[500, 500], [TimeoutError()]])
def test_switch_goes_back_to_the_gateway_when_the_test_fails(after):
    session, ec2 = _session([200, *after])
    with pytest.raises((SystemExit, TimeoutError)):
        nat.switch(session, _state(VIA_GATEWAY))
    assert ec2.replace_route.call_args.kwargs["NatGatewayId"] == "nat-1"


def test_switch_replaces_a_terminated_instance_after_the_gateway_is_gone():
    session, ec2 = _session([200])
    nat.switch(session, _state({"NetworkInterfaceId": "eni-old"}, gateway=None))
    assert ec2.replace_route.call_args.kwargs["NetworkInterfaceId"] == "eni-1"


@pytest.mark.parametrize(
    ("state", "statuses", "console"),
    [
        (_state(VIA_GATEWAY, instance=None), [200], nat.READY_MARKER),
        (_state(VIA_GATEWAY), [200], "still booting"),
        (_state(VIA_GATEWAY), [500], nat.READY_MARKER),
    ],
)
def test_switch_changes_nothing_without_its_preconditions(state, statuses, console):
    session, ec2 = _session(statuses, console)
    with pytest.raises(SystemExit):
        nat.switch(session, state)
    ec2.replace_route.assert_not_called()


@pytest.mark.parametrize(
    ("target", "status", "answer"),
    [(VIA_GATEWAY, 200, "DELETE"), (VIA_INSTANCE, 500, "DELETE"), (VIA_INSTANCE, 200, "yes")],
)
def test_gateway_is_kept_unless_unused_tested_and_confirmed(monkeypatch, target, status, answer):
    monkeypatch.setattr("builtins.input", lambda _: answer)
    session, ec2 = _session([status])
    with pytest.raises(SystemExit):
        nat.delete_gateway(session, _state(target))
    ec2.delete_nat_gateway.assert_not_called()
    ec2.release_address.assert_not_called()


def test_delete_gateway_also_releases_the_elastic_ip(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "DELETE")
    session, ec2 = _session([200])
    nat.delete_gateway(session, _state(VIA_INSTANCE))
    ec2.delete_nat_gateway.assert_called_once_with(NatGatewayId="nat-1")
    ec2.release_address.assert_called_once_with(AllocationId="eipalloc-1")


def _routes(ec2) -> list[str]:
    return [c.kwargs["NetworkInterfaceId"] for c in ec2.replace_route.call_args_list]


def _terminated(ec2) -> list[str]:
    return [i for c in ec2.terminate_instances.call_args_list for i in c.kwargs["InstanceIds"]]


def test_refresh_moves_the_route_and_terminates_the_old_instance_last():
    session, ec2 = _session([200, 200])
    nat.refresh(session, _state(VIA_INSTANCE, gateway=None))
    assert _routes(ec2) == ["eni-new"]
    assert _terminated(ec2) == ["i-1"]
    alarm = session.client("cloudwatch").put_metric_alarm.call_args.kwargs
    assert alarm["Dimensions"] == [{"Name": "InstanceId", "Value": "i-new"}]


@pytest.mark.parametrize("after", [[500, 500], [TimeoutError()]])
def test_refresh_goes_back_to_the_old_instance_when_the_test_fails(after):
    session, ec2 = _session([200, *after])
    with pytest.raises((SystemExit, TimeoutError)):
        nat.refresh(session, _state(VIA_INSTANCE, gateway=None))
    assert _routes(ec2) == ["eni-new", "eni-1"]
    assert _terminated(ec2) == ["i-new"]


def test_refresh_leaves_the_route_alone_when_the_new_instance_is_not_ready():
    session, ec2 = _session([200], console="still booting")
    with pytest.raises(SystemExit):
        nat.refresh(session, _state(VIA_INSTANCE, gateway=None))
    ec2.replace_route.assert_not_called()
    assert _terminated(ec2) == ["i-new"]


@pytest.mark.parametrize(("target", "status"), [(VIA_GATEWAY, 200), (VIA_INSTANCE, 500)])
def test_refresh_changes_nothing_without_its_preconditions(target, status):
    session, ec2 = _session([status])
    with pytest.raises(SystemExit):
        nat.refresh(session, _state(target))
    ec2.run_instances.assert_not_called()
    ec2.terminate_instances.assert_not_called()


def _discover(live_eni: str) -> dict:
    ec2 = MagicMock()
    ec2.describe_vpcs.return_value = {"Vpcs": [{"VpcId": "vpc-1"}]}
    ec2.describe_subnets.return_value = {"Subnets": [{"SubnetId": "subnet-1"}]}
    ec2.describe_security_groups.return_value = {"SecurityGroups": [{"GroupId": "sg-1"}]}
    ec2.describe_nat_gateways.return_value = {"NatGateways": []}
    ec2.describe_instances.return_value = {"Reservations": [{"Instances": [INSTANCE, NEW]}]}
    route_table = _state({"NetworkInterfaceId": live_eni})["route_table"]
    ec2.describe_route_tables.return_value = {"RouteTables": [route_table]}
    return nat.discover(ec2)


@pytest.mark.parametrize(("eni", "live", "spare"), [("eni-1", "i-1", "i-new"), ("eni-new", "i-new", "i-1")])
def test_after_an_interrupted_refresh_the_instance_with_the_route_counts_as_live(eni, live, spare):
    state = _discover(eni)
    assert (state["instance"]["InstanceId"], state["spare"]["InstanceId"]) == (live, spare)


def test_two_instances_without_the_route_stop_the_script():
    with pytest.raises(SystemExit):
        _discover("eni-other")


@pytest.mark.parametrize(("code", "passes"), [("DryRunOperation", True), ("UnauthorizedOperation", False)])
def test_check_reports_missing_launch_rights(code, passes):
    session, ec2 = _session([200])
    ec2.run_instances.side_effect = nat.ClientError({"Error": {"Code": code}}, "RunInstances")
    if passes:
        nat.check(session, _state(VIA_INSTANCE))
    else:
        with pytest.raises(SystemExit):
            nat.check(session, _state(VIA_INSTANCE))
    assert ec2.run_instances.call_args.kwargs["DryRun"] is True


@pytest.mark.parametrize("answer", [{"outbound": "ok"}, {"statusCode": 404}])
def test_monitor_needs_the_deployed_check(monkeypatch, answer):
    monkeypatch.setattr(nat, "find_topic", lambda _: "topic")
    session, _ = _session([])
    lmb, events = session.client("lambda"), session.client("events")
    lmb.invoke.side_effect = [{"Payload": io.BytesIO(json.dumps(answer).encode())}]
    lmb.exceptions.ResourceConflictException = KeyError
    events.put_targets.return_value = {"FailedEntryCount": 0}
    if "outbound" in answer:
        nat.monitor(session, _state(VIA_INSTANCE))
        assert json.loads(events.put_targets.call_args.kwargs["Targets"][0]["Input"]) == {"action": "outbound_check"}
    else:
        with pytest.raises(SystemExit):
            nat.monitor(session, _state(VIA_INSTANCE))
        events.put_rule.assert_not_called()


def test_user_data_is_valid_bash_and_reports_ready_last():
    subprocess.run(["bash", "-n"], input=nat.USER_DATA, text=True, check=True)
    assert "{print $5; exit}" in nat.USER_DATA
    assert nat.READY_MARKER in nat.USER_DATA.strip().splitlines()[-1]


def test_launch_and_alarm_arguments_match_the_aws_api():
    """botocore validates names and types against the API model without calling AWS."""
    import boto3
    from botocore.stub import ANY, Stubber

    keys = {"aws_access_key_id": "x", "aws_secret_access_key": "x", "region_name": nat.REGION}
    launch = nat.launch_arguments("ami-1", "subnet-1", "sg-1")
    ec2 = boto3.client("ec2", **keys)
    with Stubber(ec2) as stub:
        stub.add_response("run_instances", {"Instances": []}, {**launch, "UserData": ANY})
        ec2.run_instances(**launch)
    cloudwatch = boto3.client("cloudwatch", **keys)
    for alarm in (nat.alarm_arguments("i-1", "topic"), nat.check_alarm_arguments("topic")):
        with Stubber(cloudwatch) as stub:
            stub.add_response("put_metric_alarm", {}, alarm)
            cloudwatch.put_metric_alarm(**alarm)


def test_test_event_matches_the_public_query_route():
    from apps.rag_demo.api.routes import router
    from apps.rag_demo.api.schemas import QueryRequest

    event = nat.test_event()
    QueryRequest(**json.loads(event["body"]))
    assert event["rawPath"] in [f"/api/v1{route.path}" for route in router.routes]


def test_a_failed_setup_shows_its_log_without_addresses():
    console = "kernel: 10.0.0.1 up\n[  30.1] cloud-init[1610]: + dnf install\n[  31.0] cloud-init[1610]: no route to 10.0.1.7"
    log = nat.setup_log(console)
    assert log.splitlines() == ["[  30.1] cloud-init[1610]: + dnf install", "[  31.0] cloud-init[1610]: no route to <ip>"]
