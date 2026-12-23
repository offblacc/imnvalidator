import config
import util
import re
from typing import Tuple
import subshell

async def start_simulation(test_config) -> Tuple[bool, str]:
    already_running = config.state.sim_running
    await util.start_simulation()
    if already_running:
        return True, "Simulation has already started... ignoring this call; check your tests order in the config file (or report bug)"
    
    return True, util.format_pass_test('Started.')
