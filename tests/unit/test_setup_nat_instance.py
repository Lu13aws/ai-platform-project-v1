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
    "NetworkInterfaces": [{"NetworkInterfaceId": "eni-1"}],
}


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
    }


VIA_GATEWAY = {"NatGatewayId": "nat-1"}
VIA_INSTANCE = {"NetworkInterfaceId": "eni-1", "InstanceId": "i-1"}


def _session(statuses, console=nat.READY_MARKER):
    clients = {"ec2": MagicMock(), "lambda": MagicMock()}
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
    alarm = nat.alarm_arguments("i-1", "topic")
    cloudwatch = boto3.client("cloudwatch", **keys)
    with Stubber(cloudwatch) as stub:
        stub.add_response("put_metric_alarm", {}, alarm)
        cloudwatch.put_metric_alarm(**alarm)


def test_test_event_matches_the_public_query_route():
    from apps.rag_demo.api.routes import router
    from apps.rag_demo.api.schemas import QueryRequest

    event = nat.test_event()
    QueryRequest(**json.loads(event["body"]))
    assert event["rawPath"] in [f"/api/v1{route.path}" for route in router.routes]
