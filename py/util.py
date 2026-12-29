import logging
import config
import asyncio
from typing import Tuple
import pexpect
import json
import sys
from constants import AWAITS_PROMPT
import subshell
import interrupt

isatty = sys.stdout.isatty()
green_code = '\033[92m' if isatty else ''
red_code = '\033[91m' if isatty else ''
reset_code = '\033[0m' if isatty else ''
logger = logging.getLogger("imnvalidator")
    
class SimulationStartError(Exception):
    """IMUNES couldn't start the simulation."""

class SimulationWarnings(Exception):
    """The simulation is running, but IMUNES gave warnings while starting it."""

async def start_process(cmd: str, new_session=False):
    return await asyncio.create_subprocess_shell(
        cmd,
        limit=1024 * 256,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=new_session,
    )

async def start_imunes_process(cmd: str):
    """Starts IMUNES so that it always gets to finish, even if we quit before it does:
    its own session keeps Ctrl+C from the terminal away from it, and the second cat
    reads the rest of the output after we're gone (it would die writing to a closed pipe).
    """
    return await start_process(f'{{ {cmd}; }} | {{ cat; cat > /dev/null; }}', new_session=True)

def format_pass_subtest(s: str) -> None:
    return f'...{green_code}[OK]{reset_code} {s}\n'
    
def format_fail_subtest(s: str) -> None:
    return f'...{red_code}[FAIL]{reset_code} {s}\n'

def format_pass_test(s: str) -> None:
    return f'{green_code}[PASS]{reset_code} {s}'

def format_fail_test(s: str) -> None:
    return f'{red_code}[FAIL]{reset_code} {s}'

def format_end_status(s: str, status: bool) -> None:
    """Status True is success, False is failure.
    """
    return format_pass_test(s) if status else format_fail_test(s)

async def ping_check(source_node_name, target_ip, eid, timeout=2, count=2) -> Tuple[bool, str]:
    nodesh = subshell.NodeSubshell(source_node_name)

    ping_output = nodesh.send(f"ping -W {timeout} -c {count} {target_ip}")
    ping_status = nodesh.last_cmd_status == '0'
    nodesh.close()

    # Log result
    logger.debug(
        f"Pinging {target_ip} from {source_node_name}@{eid} with timeout={timeout}, count={count} "
        f"RETURNS status '{ping_status}' and output '{ping_output}'"
    )

    return ping_status, ping_output


def nodes_exist(imn_file, test_config_filepath) -> set:
    """Checks that all nodes mentioned in the json test config exist in the IMUNES scheme.
    Used to avoid stacktraces from deep within (...himage calls) saying
    node doesn't exist when connecting to it (and warn user of a, quite possibly, typo).

    When adding a new type of test TRY to have nodes the framework is connecting
    to in fields named source_node or source_nodes. If for some reason there is need for a
    different name for a field in JSON that holds nodes, add it to the list below.
    A field can hold a node, a list of nodes, or an object with nodes as keys.

    Args:
        imn_file: Path to the IMUNES scheme
        test_config_filepath: Path to the JSON test config

    Returns:
        set: A set of missing nodes.
    """

    chk_data_flds = [
        'source_node',
        'source_nodes',
        'on_nodes',
        'node',
        'src_tgt_pairs',
        'router_turnoff',
        'router_checkriptable',
        'router_checkospftable',
        'disable_link_n1',
        'disable_link_n2'
    ]

    with open(imn_file, 'r') as imn_f, open(test_config_filepath, 'r') as schema_f:
        try:
            imn_data = json.load(imn_f)
        except Exception as e:
            print("Error parsing IMUNES file as a JSON file, check your IMUNES file is in the new JSON format.")
            raise e
        
        try:
            test_data = json.load(schema_f)
        except Exception as e:
            print("Error parsing test_config file as a JSON file.")
            raise e
        
        # Extract node names and ids from IMN data, himage takes both
        imn_nodes = set(imn_data["nodes"][node]["name"] for node in imn_data["nodes"])
        imn_nodes.update(imn_data["nodes"])

        # Collect nodes from test configuration
        test_config_nodes = set()

        for test in test_data["tests"]:
            for data_field in chk_data_flds:
                try:
                    n = test[data_field]
                    if isinstance(n, list):  # a list of nodes
                        test_config_nodes.update(n)
                    elif isinstance(n, str):  # a single node
                        test_config_nodes.add(n)
                    elif isinstance(n, dict):
                        test_config_nodes.update(n.keys())
                    else:
                        raise ValueError(f'Unexpected node type: {type(n)}')
                except KeyError:
                    pass

        missing = test_config_nodes - imn_nodes
        return missing


def read_JSON_from_file(JSON_filepath: str):
    with open(JSON_filepath, "r") as json_file:
        return json.load(json_file)

def find_warnings(imunes_output: str) -> str:
    """Returns warnings from IMUNES output: each line mentioning a warning, along with the lines
    that explain it (e.g. the list of nodes), up to an empty line or the next step ("Creating links...").
    """
    found, in_warning = [], False
    for line in imunes_output.splitlines():
        line = line.strip()
        if 'warning' in line.lower():
            in_warning = True
        elif not line or line.endswith('...'):
            in_warning = False
        if in_warning:
            found.append(line)
    return '\n'.join(found)

async def start_simulation(allow_warn=False) -> bool:
    """Makes sure the simulation is running, starts it if it isn't.

    If IMUNES gave warnings while starting it, raises SimulationWarnings, which fails the test
    that called this. The simulation is left running, so each following test fails the same way,
    without starting it all over again.

    Args:
        allow_warn (bool): Don't raise on warnings, for tests that need the simulation regardless.

    Returns:
        bool: True if the simulation started without warnings.
    """
    if not config.state.sim_running:
        await _run_imunes_start()
    warnings = config.state.start_warnings
    if warnings and not allow_warn:
        raise SimulationWarnings(warnings)
    return not warnings

async def _run_imunes_start():
    imn_file = config.config.imunes_filename
    if not imn_file:
        print("Error: this test needs a simulation, but no IMUNES scheme (.imn file) was given.")
        raise SimulationStartError("No IMUNES scheme")
    print_live = config.config.VERBOSE
    config.state.imunes_output = '' # reset to empty for new sim output log
    
    cmd = f"imunes -b {imn_file}; echo $?"
    if config.config.VERBOSE:
        print(f"Starting simulation with command: {cmd.split(';')[0]}")
    else:
        print("Starting simulation")

    logger.debug(f'Starting simulation with command: {cmd.split(";")[0]}')

    config.state.sim_starting = True
    with interrupt.deferred(', the simulation has to finish starting before it can be stopped'):
        process = await start_imunes_process(cmd)  # don't need a PTY here, just start the simulation & read output

        return_code, eid = None, None
        while True:
            line = await process.stdout.readline()
            if not line:
                break
            pl = line.decode().strip()
        
            if pl not in ["0", "1"]:
                config.state.imunes_output += pl + '\n'
                if print_live:
                    print(pl)

            ## fetch and set eid
            if pl.startswith("Experiment ID ="):
                eid = pl.split()[-1]
                config.state.eid = eid
            return_code = pl
        config.state.sim_starting = False

    ## IMUNES returns 0 even if it couldn't start anything (e.g. Docker isn't running), but then there's no eid
    if return_code != "0" or not eid:
        if not print_live:
            lines = config.state.imunes_output.split('\n')
            print(format_output_frame('\n'.join(l for l in lines if '\r' not in l))) # \r is in progress counters
        print("Simulation failed to start")
        logger.debug(f"Simulation failed to start, IMUNES output:\n{config.state.imunes_output}")
        raise SimulationStartError("Simulation failed to start")

    config.state.sim_running = True
    config.state.start_warnings = find_warnings(config.state.imunes_output)
    if config.state.start_warnings:
        print("Simulation started, but with warnings.")
        logger.debug(f"Simulation started with warnings:\n{config.state.start_warnings}")
    else:
        print("Simulation started successfully.")
        logger.debug("Simulation started successfully.")

async def stop_simulation(eid=None) -> str:
    if not eid:
        eid = config.state.eid
    output = ''
    with interrupt.deferred():
        process = await start_imunes_process(f'sudo imunes -b -e {eid}')
        while True:
            line = await process.stdout.readline()
            if not line:
                break
            output += line.decode().strip() + '\n'
        if eid in config.state.all_eids:
            config.state.all_eids.remove(eid)
    config.state.sim_running = False
    return output

async def stop_all_ran_sims():
    with interrupt.deferred():
        for eid in list(config.state.all_eids): # stop_simulation() removes from the list
            await stop_simulation(eid)

async def stop_node(node: str):
    output = ''
    if config.config.is_OS_linux():
        ifaces = list()
        nodesh = subshell.NodeSubshell(node)
        ifaces = nodesh.send('ls -1 /sys/class/net')
        ifaces = [line.strip() for line in ifaces.strip().split('\n')]
        for ifc in ifaces:
            if config.config.VERBOSE:
                print(f"Shutting down interface: {ifc}")
            nodesh.send(f'ifconfig {ifc} down')
        nodesh.close()
    elif config.config.is_OS_freebsd():
        raise NotImplementedError
    return output

async def set_BER(node1: str, node2: str, ber: float) -> Tuple[bool, str]:
    hostsh = subshell.HostSubshell()
    output = hostsh.send(f'vlink -BER {ber} -e $eid {node1}:{node2}')
    cmd_status = hostsh.last_cmd_status == 0
    return cmd_status, output

async def _get_ripany_table(node: str, ripng: bool):
    nodesh = subshell.NodeSubshell(node)
    output = nodesh.send(f"vtysh -c \"show ip rip{'ng' if ripng else ''}\"")
    return output

async def get_rip_table(node: str):
    return await _get_ripany_table(node, False)

async def get_ripng_table(node: str):
    return await _get_ripany_table(node, True)

async def _get_ospfany_table(node: str, ipv6: bool):
    nodesh = subshell.NodeSubshell(node)
    output = nodesh.send(f"vtysh -c \"show ip{'v6' if ipv6 else ''} ospf route\"")
    return output

async def get_ospf_table(node:str):
    return await _get_ospfany_table(node, False)

async def get_ipv6_ospf_table(node:str):
    return await _get_ospfany_table(node, True)

def parse_rip_table(raw_rip_table: str):
    ript = dict()
    raw_rip_table = raw_rip_table.replace("\\r\\n", "\n").split("\n")
    start = False
    for line in raw_rip_table:
        if not start:
            if line.strip().startswith("Network"):
                start = True
        elif start:
            line = line.split()[1:]
            ript.update(
                {
                    line[0]: {
                        "nexthop": line[1],
                        "metric": line[2],
                        "from": line[3],
                        "tag": line[4],
                        "time": line[5] if len(line) == 6 else None,
                    }
                }
            )

    return ript
    
    
def parse_ripng_table(raw_rip_table: str):
    start = False
    beg = True
    newentry = list()
    ript = dict()
    for line in raw_rip_table.replace('\\r\\n', '\n').split('\n'):
        if not start:
            if line.strip().startswith('Network'):
                start = True
        else:
            if beg:
                newentry.append(line.split()[1]) # "Network" column
                beg = False
            else:
                newentry.extend(line.split())
                ript.update(
                    {
                        newentry[0]: {
                            "nexthop": newentry[1],
                            "via": newentry[2],
                            "metric": newentry[3],
                            "tag": newentry[4],
                            "time": newentry[5] if len(newentry) == 6 else None,
                        }
                    }
                )
                # reset to build new entry
                beg = True
                newentry = list()
    return ript


async def trace_check(source_node: str, target_ip: str):
    trace_status = False
    nodesh = subshell.NodeSubshell(source_node)
    for _ in range(20):
        nodesh.send(f'strVal=`traceroute {target_ip} | grep -v traceroute | grep {target_ip}`') # checks if dest ip found in traceroute output save to strVal
        nodesh.send('test -z "$strVal"')
        if nodesh.last_cmd_status != '0': # if strVal length is 0 - dest not found, traceroute fail, so != 0 is success
            trace_status = True # quit iterating (waiting for the network to set up)
            break
    return trace_status


def format_output_frame(s):
    """Format the output with borders and lines.
    Used mainly (probably) for returning the raw
    output from a command that failed the test.

    Args:
        s (str): The string to format.

    Returns:
        _type_: A sort of box frame is added to the output
    """
    ret_str = ""
    s = s.strip().split("\n")
    border = '=' * (max(len(line) for line in s) + 2)
    ret_str += f'    /{border}\n'
    for line in s:
        ret_str += f'   || {line}\n'
    ret_str += rf'    \{border}' + '\n'
    return ret_str
