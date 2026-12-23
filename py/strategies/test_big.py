# strategies/test_big.py

import util
import config
verbose = config.config.VERBOSE

async def test_big(test_config):
    status = await util.start_simulation(allow_warn=True)
    if status:
        return True, util.format_pass_test('Simulation started without warnings')

    output = ''
    if not verbose: # if verbose then sim creation already printed the warnings
        output += util.format_output_frame(config.state.start_warnings)
    output += util.format_fail_test('Warnings while starting simulation')
    if "Issues encountered while creating nodes" in config.state.start_warnings:
        output += '\nTry manually running test_big_resolve to find the right value of nodecreate timeout'
    return False, output
