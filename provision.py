import paramiko
import os
import yaml
import argparse
import ntplib
from datetime import datetime, timezone
import logging
import coloredlogs

config = yaml.safe_load(open("config.yaml"))

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
coloredlogs_config = config['SYSTEM']['COLOREDLOGS'].copy()
coloredlogs_config['logger'] = logger
coloredlogs.install(**coloredlogs_config)

STUPID_FUCKING_TWC_CORBA_ERROR = "twccommon.corba.CosEventChannelAdmin._objref_ProxyPushConsumer instance"

data_root = os.path.join(os.path.dirname(__file__), "output")

def enumerate_the_loathed_files():
    files = []
    for root, _, filenames in os.walk(data_root):
        for filename in filenames:
            if filename.endswith(".py"):
                files.append(os.path.join(root, filename))
                logger.info(f"Found file to upload: {filename}")
    return files

def runomni_that_white_boy(command: str):
    import shlex
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cfg = config["SFTP"]
    try:
        client.connect(hostname=cfg["IP"], port=int(cfg["PORT"]), username=cfg["USERNAME"], password=cfg["PASSWORD"], timeout=30)
        full_command = "su -l dgadmin -c " + shlex.quote(command)
        logger.info(f"Running: {full_command}")
        stdin, stdout, stderr = client.exec_command(full_command)
        # Merge streams and drain before waiting, avoiding separate SSH buffer deadlocks.
        channel = stdout.channel
        channel.set_combine_stderr(True)
        output = stdout.read().decode("utf-8", errors="replace")
        error = stderr.read().decode("utf-8", errors="replace")
        status = channel.recv_exit_status()
        combined = "\n".join(x for x in (output, error) if x)
        if combined.strip():
            logger.info(combined.strip())
        if status != 0:
            raise RuntimeError(f"IntelliStar command failed (exit {status}): {combined.strip()}")
        if "Traceback (most recent call last)" in combined and STUPID_FUCKING_TWC_CORBA_ERROR not in combined:
            raise RuntimeError(f"IntelliStar loader traceback: {combined.strip()}")
    finally:
        client.close()

def sync_that_funky_time_white_boy():
    ntpservers = config['SYSTEM']['NTP_SERVERS']
    ntpnow = None
    freebsd_timestamp = None
    
    for server in ntpservers:
        try:
            ntpnow = ntplib.NTPClient().request(host=server)
            logger.info(f"Queried NTP server: {server}")
            freebsd_timestamp = datetime.fromtimestamp(float(ntpnow.tx_time), tz=timezone.utc).strftime("%Y%m%d%H%M.%S")
            logger.info("Syncing your time... Your timestamp is: " + freebsd_timestamp)
            break
        except Exception as e:
            logger.warning(f"Failed to query {server}: {e}")

    if not ntpnow or freebsd_timestamp is None:
        logger.warning("Could not query any NTP server. Syncing time from host clock instead.")
        utcnow = datetime.now(timezone.utc)
        freebsd_timestamp = utcnow.strftime("%Y%m%d%H%M.%S")
        logger.info("Syncing your time... Your timestamp is: " + freebsd_timestamp)
    
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(hostname=config['SFTP']['IP'], port=config['SFTP']['PORT'], username=config['SFTP']['USERNAME'], password=config['SFTP']['PASSWORD'])
        if not isinstance(freebsd_timestamp, str) or not freebsd_timestamp:
            raise ValueError("freebsd_timestamp is not a valid string")
        command = "date -u " + freebsd_timestamp
        stdin, stdout, stderr = client.exec_command(command)

        output = stdout.read().decode("utf-8", errors="replace")
        error = stderr.read().decode("utf-8", errors="replace")

        if error and not STUPID_FUCKING_TWC_CORBA_ERROR in error:
            logger.error(f"Error from remote time sync execution: {error}")

    except Exception as e:
        logger.error(f"SSH Connection failed: {e}")
    finally:
        client.close()

def sftp_upload(product: str):
    import errno
    import posixpath
    import re
    import stat
    import subprocess
    import sys
    import time

    base = os.path.dirname(os.path.abspath(__file__))
    image_root = os.path.join(base, "radar")
    remote_root = "/twc/data/volatile/images/radar/us"
    load_path = os.path.join(base, "output", "radarload.py")
    remote_load = "/home/dgadmin/radarload.py"
    pattern = re.compile(r"(\d+)\.(\d+)\.tif\Z")
    do_radar = product in ("radar", "all")
    if do_radar:
        subprocess.run([sys.executable, os.path.join(base, "radar.py")], cwd=base, check=True)
        if not os.path.isfile(load_path):
            raise RuntimeError("Radar generator did not produce radarload.py")
        # Read exactly the frames selected by the generator, not unrelated files.
        with open(load_path, encoding="ascii") as loader:
            names = re.findall(r"/twc/data/volatile/images/radar/us/(\d+\.\d+\.tif)", loader.read())
        if not names:
            raise RuntimeError("Radar loader contains no frames")
        for name in names:
            if not os.path.isfile(os.path.join(image_root, name)):
                raise RuntimeError(f"Missing local radar frame: {name}")

    cfg = config["SFTP"]
    transport = paramiko.Transport((cfg["IP"], int(cfg["PORT"])))
    sftp = None
    def ensure_dir(directory):
        try:
            if not stat.S_ISDIR(sftp.stat(directory).st_mode):
                raise RuntimeError(f"Not a remote directory: {directory}")
        except OSError as exc:
            if exc.errno != errno.ENOENT:
                raise
            parent = posixpath.dirname(directory)
            if parent and parent != directory:
                ensure_dir(parent)
            sftp.mkdir(directory)
    try:
        transport.connect(username=cfg["USERNAME"], password=cfg["PASSWORD"])
        sftp = paramiko.SFTPClient.from_transport(transport)
        if do_radar:
            ensure_dir(remote_root)
            for name in names:
                local = os.path.join(image_root, name)
                remote = posixpath.join(remote_root, name)
                # Re-upload even if a file exists: older encoders may have produced bad TIFFs.
                sftp.put(local, remote, confirm=True)
                sftp.chmod(remote, 0o644)
                logger.info(f"Uploaded radar image {name}")
            ensure_dir(posixpath.dirname(remote_load))
            sftp.put(load_path, remote_load, confirm=True)
            sftp.chmod(remote_load, 0o644)
            runomni_that_white_boy(f"runomni /twc/util/loadSCMTconfig.pyc {remote_load}")
            logger.info(f"Registered {len(names)} radar frames with IntelliStar")
            now = int(time.time())
            for name in sftp.listdir(remote_root):
                match = pattern.fullmatch(name)
                if match and int(match.group(2)) <= now and name not in names:
                    sftp.remove(posixpath.join(remote_root, name))
                    logger.info(f"Removed expired radar frame {name}")
        if product in ("text_data", "all"):
            for file_path in enumerate_the_loathed_files():
                if os.path.basename(file_path) == "radarload.py":
                    continue
                rel = os.path.relpath(file_path, data_root).replace(os.sep, "/")
                remote = posixpath.join("/home/dgadmin", rel)
                ensure_dir(posixpath.dirname(remote))
                sftp.put(file_path, remote)
                runomni_that_white_boy(f"runomni /twc/util/loadSCMTconfig.pyc {remote}")
    finally:
        if sftp is not None:
            sftp.close()
        transport.close()

def set_bulletin(ugc: str, pil: str, pilext: str, bulletinText: str, expirSec: str):
    escaped_text = bulletinText.replace('"', '\\"')
    
    cmd = f'runomni /twc/util/setBulletin.pyc --ugc {ugc} --pil {pil} --pilExt {pilext} --text "{escaped_text}" --dispExpir {expirSec} --expir {expirSec}'
    runomni_that_white_boy(cmd)



if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', action='store', help="Run a specific job. Available jobs: data, timesync, radar, bulletin", default="data")
    parser.add_argument('--bulletinParams', action='store', help="Parameters for bulletin job in format UGC|PIL|PILEXT|TEXT|EXPIRSEC", default="")
    args = parser.parse_args()
    if args.job == "data":
        sftp_upload("text_data")
    if args.job == "timesync":
        sync_that_funky_time_white_boy()
    if args.job == "radar":
        sftp_upload("radar")
    if args.job == "all":
        sync_that_funky_time_white_boy()
        sftp_upload("all")
    if args.job == "bulletin":
        if args.bulletinParams:
            params = args.bulletinParams.split("|")
            if len(params) == 5:
                set_bulletin(params[0], params[1], params[2], params[3], params[4])
            else:
                logger.error("Invalid bulletinParams format. Expected format: UGC|PIL|PILEXT|TEXT|EXPIRSEC")
        else:
            logger.error("No bulletinParams provided for bulletin job.")
    if args.bulletinParams and args.job != "bulletin":
        logger.error("bulletinParams provided but job is not set to bulletin or is none.")
    if args.job == None:
        logger.error("No job specified. Use --job to specify a job to run.")
        parser.print_help()