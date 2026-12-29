#!/usr/bin/env python3
"""
Replace the NAT gateway of ai-platform-vpc with a small NAT instance.

The gateway costs about 39 USD/month (0.052 USD/hour, eu-central-1) for a few LLM calls and feed
downloads. A t4g.nano does the same job for about 4 USD (0.0048 USD/hour plus an 8 GB disk).
Trade-off: one instance in one zone. While it is down, the Lambda functions reach the database but
not Secrets Manager, OpenAI, Anthropic or the radar sources. AWS moves it to healthy hardware by
itself; an alarm reboots it when the operating system hangs and sends a mail.

Upkeep (the operating system of a NAT instance is ours to maintain, not AWS's):

    python3 scripts/setup_nat_instance.py --check             # does outbound traffic work? may we replace?
    python3 scripts/setup_nat_instance.py --refresh           # replace the instance by a patched one
    python3 scripts/setup_nat_instance.py --monitor           # daily outbound check with a mail on failure

--refresh starts a second instance from the newest Amazon Linux image, moves the route, tests, and only
then terminates the old one; if the test fails, the route goes back. Open outbound connections break
at the switch, so run it outside the pipeline times. .github/workflows/nat-instance.yml runs --check
and --refresh with the role from scripts/setup_github_oidc.py. Planned once per quarter.

The original move away from the gateway, in four separate steps:

    python3 scripts/setup_nat_instance.py                     # show the current state, change nothing
    python3 scripts/setup_nat_instance.py --create            # start the instance, traffic unchanged
    python3 scripts/setup_nat_instance.py --switch            # route through it, test, undo on failure
    python3 scripts/setup_nat_instance.py --rollback          # route back to the NAT gateway
    python3 scripts/setup_nat_instance.py --delete-gateway    # delete gateway + its Elastic IP

--switch interrupts open outbound connections for a moment. --rollback works until
--delete-gateway; afterwards scripts/setup_vpc.py creates a new gateway, and the default route has
to be pointed at it by hand. Savings start with --delete-gateway: until then both are billed.

Needs only Python and boto3, so it also runs in AWS CloudShell with an admin login. Re-running is
safe: resources are found by their Name tag.

The instance has no key pair and accepts traffic only from the Lambda security group. If it is broken
beyond repair, terminate it and run --create and --switch; until then the functions have no internet.
"""

import argparse
import contextlib
import json
import re
import sys
import time

import boto3
from botocore.exceptions import ClientError

REGION = "eu-central-1"
PROJECT = "ai-platform"
INSTANCE_TYPE = "t4g.nano"
AMI_PARAMETER = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
NAT_NAME = f"{PROJECT}-nat-instance"
ALARM_NAME = f"{NAT_NAME}-unhealthy"
TOPIC_NAME = "ai-platform-radar-notifications"
TEST_FUNCTION = "ai-platform-rag-demo"
CHECK_RULE = f"{PROJECT}-outbound-check"
CHECK_SCHEDULE = "cron(30 4 * * ? *)"  # daily 04:30 UTC, before the first pipeline at 06:00
CHECK_ALARM = f"{TEST_FUNCTION}-errors"
READY_MARKER = "NAT-INSTANCE-READY"
DEFAULT_ROUTE = "0.0.0.0/0"

# Steps from the AWS guide "NAT instances". The swap file comes first: dnf can run out of memory on
# the 0.5 GB of a t4g.nano. `set -e` keeps the marker away from the console if any step fails.
USER_DATA = f"""#!/bin/bash
set -euxo pipefail
dd if=/dev/zero of=/swapfile bs=1M count=1024
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
for attempt in 1 2 3 4 5; do dnf install -y iptables-services && break; sleep 15; done
rpm -q iptables-services
echo 'net.ipv4.ip_forward=1' > /etc/sysctl.d/90-nat.conf
sysctl -p /etc/sysctl.d/90-nat.conf
systemctl enable --now iptables
IFACE=$(ip -o -4 route show default | awk '{{print $5; exit}}')
iptables -t nat -A POSTROUTING -o "$IFACE" -j MASQUERADE
iptables -F FORWARD
service iptables save
echo '{READY_MARKER}' > /dev/console
"""


def tags(resource_type: str, name: str) -> list[dict]:
    return [{
        "ResourceType": resource_type,
        "Tags": [{"Key": "Name", "Value": name}, {"Key": "Project", "Value": PROJECT}],
    }]


def only(items: list, what: str):
    """The single element of `items`; stops instead of guessing between several."""
    if len(items) != 1:
        raise SystemExit(f"ERROR: expected one {what}, found {len(items)}. Nothing changed.")
    return items[0]


def name_filter(name: str) -> dict:
    return {"Name": "tag:Name", "Values": [name]}


def discover(ec2) -> dict:
    """Everything the steps need, read from the account (no infra/vpc_config.json required)."""
    vpc = only(ec2.describe_vpcs(Filters=[name_filter(f"{PROJECT}-vpc")])["Vpcs"], "VPC")
    in_vpc = {"Name": "vpc-id", "Values": [vpc["VpcId"]]}
    subnet = only(
        ec2.describe_subnets(Filters=[in_vpc, name_filter(f"{PROJECT}-public-1a")])["Subnets"],
        "public subnet 1a",
    )
    route_table = only(
        ec2.describe_route_tables(Filters=[in_vpc, name_filter(f"{PROJECT}-private-rt")])["RouteTables"],
        "private route table",
    )
    lambda_sg = only(
        ec2.describe_security_groups(
            Filters=[in_vpc, {"Name": "group-name", "Values": [f"{PROJECT}-lambda-sg"]}]
        )["SecurityGroups"],
        "Lambda security group",
    )
    gateways = ec2.describe_nat_gateways(
        Filters=[in_vpc, {"Name": "state", "Values": ["pending", "available"]}]
    )["NatGateways"]
    instances = [
        i
        for r in ec2.describe_instances(Filters=[
            in_vpc,
            name_filter(NAT_NAME),
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]},
        ])["Reservations"]
        for i in r["Instances"]
    ]
    # Two instances: --refresh was interrupted. The one that carries the route is the live one.
    target = default_target(route_table)
    instances.sort(key=lambda i: instance_eni(i) != target)
    if len(gateways) > 1 or len(instances) > 2 or (len(instances) == 2 and instance_eni(instances[0]) != target):
        raise SystemExit(f"ERROR: {len(gateways)} NAT gateways and {len(instances)} NAT instances. Nothing changed.")
    return {
        "vpc_id": vpc["VpcId"],
        "subnet_id": subnet["SubnetId"],
        "route_table": route_table,
        "lambda_sg_id": lambda_sg["GroupId"],
        "gateway": gateways[0] if gateways else None,
        "instance": instances[0] if instances else None,
        "spare": instances[1] if len(instances) == 2 else None,
    }


def default_target(route_table: dict) -> str:
    """ID the private subnets send internet traffic to (nat-... or eni-...), '' without a route."""
    for route in route_table["Routes"]:
        if route.get("DestinationCidrBlock") == DEFAULT_ROUTE:
            return route.get("NatGatewayId") or route.get("NetworkInterfaceId") or ""
    return ""


def instance_eni(instance: dict) -> str:
    interfaces = instance["NetworkInterfaces"]
    return interfaces[0]["NetworkInterfaceId"] if interfaces else ""


def instance_group(instance: dict) -> str:
    return instance["NetworkInterfaces"][0]["Groups"][0]["GroupId"]


def uses_instance(state: dict) -> bool:
    instance = state["instance"]
    return bool(instance) and default_target(state["route_table"]) == instance_eni(instance)


def show(state: dict) -> None:
    gateway, instance = state["gateway"], state["instance"]
    target = "NAT instance" if uses_instance(state) else (default_target(state["route_table"]) or "none")
    print(f"  NAT gateway  : {gateway['NatGatewayId'] if gateway else 'none'}")
    print(f"  NAT instance : {instance['InstanceId'] + ' ' + instance['State']['Name'] if instance else 'none'}")
    print(f"  default route: {target}")
    if instance and instance.get("LaunchTime"):
        print(f"  started      : {instance['LaunchTime']:%Y-%m-%d}")
    if state.get("spare"):
        print(f"  left over    : {state['spare']['InstanceId']} (--refresh removes it)")


def ensure_security_group(ec2, vpc_id: str, lambda_sg_id: str) -> str:
    name = f"{NAT_NAME}-sg"
    found = ec2.describe_security_groups(Filters=[
        {"Name": "vpc-id", "Values": [vpc_id]},
        {"Name": "group-name", "Values": [name]},
    ])["SecurityGroups"]
    if found:
        group = found[0]
        sg_id, rules = group["GroupId"], group["IpPermissions"]
    else:
        sg_id = ec2.create_security_group(
            GroupName=name,
            Description="NAT instance - inbound from the Lambda functions only",
            VpcId=vpc_id,
            TagSpecifications=tags("security-group", name),
        )["GroupId"]
        rules = []
    if not rules:
        ec2.authorize_security_group_ingress(
            GroupId=sg_id,
            IpPermissions=[{"IpProtocol": "-1", "UserIdGroupPairs": [{"GroupId": lambda_sg_id}]}],
        )
    print(f"  [ok] security group {sg_id}")
    return sg_id


def launch_arguments(ami_id: str, subnet_id: str, sg_id: str) -> dict:
    """Arguments for ec2.run_instances."""
    return {
        "ImageId": ami_id,
        "InstanceType": INSTANCE_TYPE,
        "MinCount": 1,
        "MaxCount": 1,
        "UserData": USER_DATA,
        "NetworkInterfaces": [{
            "DeviceIndex": 0,
            "SubnetId": subnet_id,
            "Groups": [sg_id],
            "AssociatePublicIpAddress": True,
            "DeleteOnTermination": True,
        }],
        "BlockDeviceMappings": [{
            "DeviceName": "/dev/xvda",
            "Ebs": {"VolumeSize": 8, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True},
        }],
        # T4g gets no launch credits: in standard mode a new nano is held at 5 % CPU, and installing one
        # package took longer than 10 minutes. The burst of the setup is paid back within the day; only a
        # sustained load would cost extra (0.04 USD per vCPU hour).
        "CreditSpecification": {"CpuCredits": "unlimited"},
        "MetadataOptions": {"HttpTokens": "required"},
        "TagSpecifications": tags("instance", NAT_NAME) + tags("volume", NAT_NAME),
    }


def alarm_arguments(instance_id: str, topic_arn: str) -> dict:
    """Arguments for cloudwatch.put_metric_alarm: reboot (and mail) after 3 failed minutes."""
    return {
        "AlarmName": ALARM_NAME,
        "AlarmDescription": "The NAT instance does not respond. Without it the Lambda functions have no internet.",
        "Namespace": "AWS/EC2",
        "MetricName": "StatusCheckFailed_Instance",
        "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
        "Statistic": "Maximum",
        "Period": 60,
        "EvaluationPeriods": 3,
        "Threshold": 1,
        "ComparisonOperator": "GreaterThanOrEqualToThreshold",
        "AlarmActions": [f"arn:aws:automate:{REGION}:ec2:reboot"] + ([topic_arn] if topic_arn else []),
    }


def find_topic(sns) -> str:
    for page in sns.get_paginator("list_topics").paginate():
        for topic in page["Topics"]:
            if topic["TopicArn"].endswith(f":{TOPIC_NAME}"):
                return topic["TopicArn"]
    return ""


def setup_log(output: str) -> str:
    """Last lines our own setup wrote to the console, without IP addresses (workflow logs are public)."""
    lines = [line for line in output.splitlines() if "cloud-init[" in line]
    text = "\n".join(line.strip()[:200] for line in lines[-30:])
    return re.sub(r"\b\d{1,3}(\.\d{1,3}){3}\b", "<ip>", text)


def is_ready(ec2, instance_id: str) -> bool:
    output = ec2.get_console_output(InstanceId=instance_id, Latest=True).get("Output", "")
    # The marker also shows up in the `set -x` trace of the echo command, which runs only after every
    # other step has succeeded, so either occurrence proves the setup is complete.
    return READY_MARKER in output


def create(session, state: dict) -> None:
    ec2 = session.client("ec2")
    if state["instance"]:
        instance_id = state["instance"]["InstanceId"]
        if state["instance"]["State"]["Name"] != "running":
            raise SystemExit(f"ERROR: {instance_id} exists but is not running. Start or terminate it first.")
        print(f"  [ok] instance exists: {instance_id}")
    else:
        sg_id = ensure_security_group(ec2, state["vpc_id"], state["lambda_sg_id"])
        instance_id = launch(session, state["subnet_id"], sg_id)["InstanceId"]
        print(f"  [ok] instance started: {instance_id} ({INSTANCE_TYPE})")
    set_alarm(session, instance_id)
    prepare(ec2, instance_id)
    print("  [ok] ready. Traffic is unchanged. Next: --switch")


def newest_image(session) -> str:
    return session.client("ssm").get_parameter(Name=AMI_PARAMETER)["Parameter"]["Value"]


def launch(session, subnet_id: str, sg_id: str) -> dict:
    launched = session.client("ec2").run_instances(**launch_arguments(newest_image(session), subnet_id, sg_id))
    return launched["Instances"][0]


def prepare(ec2, instance_id: str) -> None:
    """Let the instance forward packets and wait until its own setup has finished."""
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    # A NAT forwards packets that are not addressed to it; EC2 drops those by default.
    ec2.modify_instance_attribute(InstanceId=instance_id, SourceDestCheck={"Value": False})
    print("  waiting for the setup inside the instance (up to 10 minutes) ...")
    for _ in range(40):
        if is_ready(ec2, instance_id):
            return
        time.sleep(15)
    output = ec2.get_console_output(InstanceId=instance_id, Latest=True).get("Output", "")
    print(f"  console of the new instance ({len(output)} characters), last lines of the setup:")
    print(setup_log(output) or "  none")
    raise SystemExit("ERROR: the instance did not report ready. Traffic is unchanged; do not switch.")


def set_alarm(session, instance_id: str) -> None:
    topic_arn = find_topic(session.client("sns"))
    session.client("cloudwatch").put_metric_alarm(**alarm_arguments(instance_id, topic_arn))
    print(f"  [ok] alarm {ALARM_NAME}" + ("" if topic_arn else " (no mail: SNS topic not found)"))


def test_event() -> dict:
    """API Gateway event for one public question: needs an embedding and an LLM call over the internet."""
    path = "/api/v1/query"
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"content-type": "application/json", "host": "localhost"},
        "requestContext": {
            "http": {"method": "POST", "path": path, "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1", "userAgent": "nat-test"},
            "stage": "$default",
        },
        "body": json.dumps({"question": "What is the NIST Cybersecurity Framework?", "top_k": 1}),
        "isBase64Encoded": False,
    }


def outbound_works(lmb) -> bool:
    response = lmb.invoke(FunctionName=TEST_FUNCTION, Payload=json.dumps(test_event()).encode())
    result = json.loads(response["Payload"].read())
    status = result.get("statusCode") if isinstance(result, dict) else None
    print(f"  test question through {TEST_FUNCTION}: status {status}")
    return status == 200 and "FunctionError" not in response


def switch(session, state: dict) -> None:
    ec2, lmb = session.client("ec2"), session.client("lambda")
    instance, gateway = state["instance"], state["gateway"]
    if not instance or instance["State"]["Name"] != "running":
        raise SystemExit("ERROR: no running NAT instance. Run --create first.")
    if uses_instance(state):
        print("  [ok] the route already uses the NAT instance")
        if not outbound_works(lmb):
            raise SystemExit("ERROR: the test failed. Run --rollback if the gateway still exists.")
        return
    if not is_ready(ec2, instance["InstanceId"]):
        raise SystemExit("ERROR: the NAT instance has not reported ready. Nothing changed.")
    # Without a gateway this replaces a terminated instance: nothing to compare with or go back to.
    if gateway and not outbound_works(lmb):
        raise SystemExit("ERROR: the test already fails through the NAT gateway. Nothing changed.")

    route = {"RouteTableId": state["route_table"]["RouteTableId"], "DestinationCidrBlock": DEFAULT_ROUTE}
    ec2.replace_route(**route, NetworkInterfaceId=instance_eni(instance))
    print("  [ok] route points to the NAT instance, testing ...")
    time.sleep(15)
    works = False
    try:
        # Connections opened through the gateway break with the switch, so one retry is fair.
        works = outbound_works(lmb) or outbound_works(lmb)
    finally:
        if not works and gateway:
            ec2.replace_route(**route, NatGatewayId=gateway["NatGatewayId"])
            print("  [undo] test failed, the route points to the NAT gateway again")
    if not works:
        raise SystemExit("ERROR: no internet through the NAT instance.")
    print("  [ok] done." + (" Let the weekly pipelines run once, then: --delete-gateway" if gateway else ""))


def refresh(session, state: dict) -> None:
    """Replace the live instance by one from the newest image; the old one goes last."""
    ec2, lmb, old = session.client("ec2"), session.client("lambda"), state["instance"]
    if not uses_instance(state):
        raise SystemExit("ERROR: traffic does not use a NAT instance. Nothing changed.")
    if not outbound_works(lmb):
        raise SystemExit("ERROR: the test already fails with the current instance. Nothing changed.")
    if state["spare"]:
        ec2.terminate_instances(InstanceIds=[state["spare"]["InstanceId"]])
        print("  [ok] instance left over from an interrupted run terminated")

    new = launch(session, state["subnet_id"], instance_group(old))
    print("  [ok] new instance started from the newest image")
    route = {"RouteTableId": state["route_table"]["RouteTableId"], "DestinationCidrBlock": DEFAULT_ROUTE}
    works = switched = False
    try:
        prepare(ec2, new["InstanceId"])
        switched = True  # set first: a failed call may still have moved the route
        ec2.replace_route(**route, NetworkInterfaceId=instance_eni(new))
        print("  [ok] route points to the new instance, testing ...")
        time.sleep(15)
        # Connections opened through the old instance break with the switch, so one retry is fair.
        works = outbound_works(lmb) or outbound_works(lmb)
    finally:
        if not works:
            if switched:
                ec2.replace_route(**route, NetworkInterfaceId=instance_eni(old))
            ec2.terminate_instances(InstanceIds=[new["InstanceId"]])
            print("  [undo] the old instance stays in use, the new one is terminated")
    if not works:
        raise SystemExit("ERROR: no internet through the new instance.")
    set_alarm(session, new["InstanceId"])  # before the old one goes: there is always a watched instance
    ec2.terminate_instances(InstanceIds=[old["InstanceId"]])
    print("  [ok] done, the old instance is terminated")


def check(session, state: dict) -> None:
    """Outbound test plus a dry run of the launch, so missing rights show up before a real --refresh."""
    if not uses_instance(state):
        raise SystemExit("ERROR: traffic does not use a NAT instance.")
    if not outbound_works(session.client("lambda")):
        raise SystemExit("ERROR: no internet through the NAT instance.")
    group = instance_group(state["instance"])
    arguments = launch_arguments(newest_image(session), state["subnet_id"], group)
    try:
        session.client("ec2").run_instances(**arguments, DryRun=True)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "DryRunOperation":
            raise SystemExit(f"ERROR: launching a new instance would fail: {exc.response['Error']['Code']}") from exc
    print("  [ok] outbound traffic works, a replacement could be started")


def monitor(session, state: dict) -> None:
    """Daily outbound check by the function itself. It fails without internet; the alarm sends the mail.

    The mail does not depend on the NAT instance: CloudWatch sends it from outside the VPC.
    """
    lmb, events = session.client("lambda"), session.client("events")
    topic_arn = find_topic(session.client("sns"))
    if not topic_arn:
        raise SystemExit("ERROR: SNS topic not found, the alarm would reach nobody. Nothing changed.")
    payload = json.dumps({"action": "outbound_check"})
    response = lmb.invoke(FunctionName=TEST_FUNCTION, Payload=payload.encode())
    result = json.loads(response["Payload"].read())
    if "FunctionError" in response or result.get("outbound") != "ok":
        raise SystemExit("ERROR: outbound_check failed or is not deployed yet. Nothing changed.")

    function_arn = lmb.get_function_configuration(FunctionName=TEST_FUNCTION)["FunctionArn"]
    rule_arn = events.put_rule(
        Name=CHECK_RULE, ScheduleExpression=CHECK_SCHEDULE, State="ENABLED",
        Description="Daily check that the Lambda functions reach the internet through the NAT instance",
    )["RuleArn"]
    with contextlib.suppress(lmb.exceptions.ResourceConflictException):  # already allowed
        lmb.add_permission(
            FunctionName=TEST_FUNCTION, StatementId=CHECK_RULE, Action="lambda:InvokeFunction",
            Principal="events.amazonaws.com", SourceArn=rule_arn,
        )
    failed = events.put_targets(Rule=CHECK_RULE, Targets=[{"Id": "1", "Arn": function_arn, "Input": payload}])
    if failed.get("FailedEntryCount"):
        raise SystemExit("ERROR: the schedule has no target. Run --monitor again.")
    session.client("cloudwatch").put_metric_alarm(**check_alarm_arguments(topic_arn))
    print(f"  [ok] daily check ({CHECK_SCHEDULE}) and alarm {CHECK_ALARM}")


def check_alarm_arguments(topic_arn: str) -> dict:
    return {
        "AlarmName": CHECK_ALARM,
        "AlarmDescription": (
            f"{TEST_FUNCTION} failed. Around 04:30 UTC: the daily outbound check, so the NAT instance probably "
            "forwards nothing (scripts/setup_nat_instance.py). Any other time: a request crashed or timed out."
        ),
        "Namespace": "AWS/Lambda",
        "MetricName": "Errors",
        "Dimensions": [{"Name": "FunctionName", "Value": TEST_FUNCTION}],
        "Statistic": "Sum",
        "Period": 300,
        "EvaluationPeriods": 1,
        "Threshold": 1,
        "ComparisonOperator": "GreaterThanOrEqualToThreshold",
        "TreatMissingData": "notBreaching",
        "AlarmActions": [topic_arn],
    }


def rollback(session, state: dict) -> None:
    if not state["gateway"]:
        raise SystemExit("ERROR: the NAT gateway no longer exists. Create one with scripts/setup_vpc.py.")
    session.client("ec2").replace_route(
        RouteTableId=state["route_table"]["RouteTableId"],
        DestinationCidrBlock=DEFAULT_ROUTE,
        NatGatewayId=state["gateway"]["NatGatewayId"],
    )
    print("  [ok] the route points to the NAT gateway")


def delete_gateway(session, state: dict) -> None:
    ec2, gateway = session.client("ec2"), state["gateway"]
    if not gateway:
        raise SystemExit("No NAT gateway found, nothing to delete.")
    if not uses_instance(state):
        raise SystemExit("ERROR: traffic does not use the NAT instance yet. Run --switch first.")
    if not outbound_works(session.client("lambda")):
        raise SystemExit("ERROR: the test through the NAT instance failed. Gateway kept.")
    gateway_id = gateway["NatGatewayId"]
    if input(f"  Delete {gateway_id} and release its Elastic IP? Type DELETE: ").strip() != "DELETE":
        raise SystemExit("Not confirmed, nothing deleted.")
    ec2.delete_nat_gateway(NatGatewayId=gateway_id)
    ec2.get_waiter("nat_gateway_deleted").wait(NatGatewayIds=[gateway_id])
    print(f"  [ok] {gateway_id} deleted")
    for address in gateway["NatGatewayAddresses"]:
        ec2.release_address(AllocationId=address["AllocationId"])
        print("  [ok] Elastic IP released (an unused one is billed too)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    step = parser.add_mutually_exclusive_group()
    for flag, action in (
        ("--check", check), ("--refresh", refresh), ("--monitor", monitor),
        ("--create", create), ("--switch", switch), ("--rollback", rollback), ("--delete-gateway", delete_gateway),
    ):
        step.add_argument(flag, dest="action", action="store_const", const=action)
    args = parser.parse_args()

    session = boto3.Session(region_name=REGION)
    state = discover(session.client("ec2"))
    show(state)
    if args.action:
        args.action(session, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
