import datetime
import time

import boto3

from .config import ec2_configuration
from .utils import configure_logger

# Planned public-demo downtime window (UTC). During the window the daily
# reset takes the demo instance down instead of rebuilding it, the health
# check reports the downtime instead of failing, and the purge skips. The
# first scheduled reset after the window ends brings the demo back
# automatically. Date-based, so it stays inert afterwards.
HOLIDAY_START = datetime.datetime(2026, 12, 24, 4, 0,
                                  tzinfo=datetime.timezone.utc)
HOLIDAY_END = datetime.datetime(2027, 1, 2, 5, 0,
                                tzinfo=datetime.timezone.utc)


def is_holiday(now=None, force=False):
    """True inside the planned downtime window (or when forced for testing)."""
    if force:
        return True
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    return HOLIDAY_START <= now < HOLIDAY_END


def take_down(debug=False):
    """Back up the logs of the instance holding the demo EIP and terminate it.

    Idempotent: with no instance holding the Elastic IP there is nothing
    to do. Only the production instance is terminated; anything else
    holding the EIP (e.g. a maintenance instance) is left running and
    reported. Terminates only after the log backup succeeded, so a failed
    backup leaves the demo up for the next run to retry.
    """
    logger = configure_logger(debug)
    region = ec2_configuration['ec2_region']
    ec2_client = boto3.client('ec2', region_name=region)

    addresses = ec2_client.describe_addresses(
        PublicIps=[ec2_configuration['instance_elastic_ip']])
    instance_id = addresses['Addresses'][0].get('InstanceId')

    if not instance_id:
        logger.info("No instance holds the demo EIP, nothing to take down")
        return "FreeIPA Demo is already down"

    instance = boto3.resource('ec2', region_name=region).Instance(instance_id)
    name = next((t['Value'] for t in instance.tags or []
                 if t['Key'] == 'Name'), '')
    if name != ec2_configuration['instance_instance_name']:
        logger.info("EIP held by {} ({}), not the production instance"
                    .format(instance_id, name))
        return "FreeIPA Demo EIP is held by a non-production instance, left running"

    # Back up the logs before termination, mirroring the reset flow
    ssm_client = boto3.client('ssm')
    resp = ssm_client.send_command(
        DocumentName="AWS-RunShellScript",
        Parameters={'commands': ['/root/bin/upload-backup-to-s3.sh']},
        InstanceIds=[instance_id],
        TimeoutSeconds=60,
        Comment="Back up FreeIPA demo logs before holiday downtime")
    command_id = resp['Command']['CommandId']

    for _ in range(36):
        r = ssm_client.list_commands(CommandId=command_id)
        if r['Commands'][0]['CompletedCount'] > 0:
            status = r['Commands'][0]['Status']
            logger.info("Log backup finished with status {}".format(status))
            if status != 'Success':
                raise RuntimeError("Log backup failed ({}), not terminating {}"
                                   .format(status, instance_id))
            break
        time.sleep(5)
    else:
        raise RuntimeError("Log backup timed out, not terminating {}"
                           .format(instance_id))

    ec2_client.terminate_instances(InstanceIds=[instance_id])
    logger.info("Terminated {}".format(instance_id))
    return "FreeIPA Demo taken down for the holidays"
