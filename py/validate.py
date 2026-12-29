import sys
import json
import asyncio
import util
import argparse
import util
import time
import logging
import importlib
import os
import config
import traceback
import interrupt

logger = logging.getLogger("imnvalidator")

async def main(imn_file, config_filepath, verbose, validate_install):
    config.config.VERBOSE = verbose
    config.config.validate_installation = validate_install
    
    if validate_install: # you got configs (and schemes, if needed) in tests/*/; get and set config variables, don't forget them
        total_failed = await validate_installation()
        return total_failed
    else: # you got config_filepath (and imn_file, if needed) as args
        return await validate_simulation(imn_file, config_filepath)


async def validate_installation():
    # for each test_config.json (& scheme.imn, if there is one) run validate_simulation(), then work out the quirks
    total_num_failed, names_failed = 0, []
    for dir in config.config.test_dir.iterdir():
        if not dir.is_dir():
            continue # we need subdirs
        if dir.name.startswith('.'):
            continue # ignore hidden (or ignored on purpose with . prepended)
        schemefile = dir / config.config.scheme_name
        configfile = dir / config.config.test_config_name
        if not os.path.isfile(configfile):
            continue # not a test
        if not os.path.isfile(schemefile):
            schemefile = None # fine for tests that don't need a simulation
        
        ## ================= EXPLICITLY AVOID =================
        if dir.name == 'big_simulation_resolve': # TODO make this a list here for easier adding...
            continue
        ## =====================================================
        
        print(f"Starting test {dir.name}")
        try:
            num_failed = await validate_simulation(schemefile, configfile, valinst=True)
            total_num_failed += num_failed
            if num_failed != 0:
                names_failed.append(dir.name)
        except Exception as e:
            names_failed.append(dir.name)
            total_num_failed += 1 # inconsistency with += num_failed above, but not that important
            print(f"Test {dir.name} ended with an exception:")
            print(e)
            print(f"Cleaning up after this sim and continuing with other tests")
        # cleanup after each one
        await util.stop_all_ran_sims()
            
    print(f"Number of failed tests: {total_num_failed}")
    if total_num_failed != 0:
        print(f"Tests failed: {', '.join(names_failed)}")
    return total_num_failed

async def validate_simulation(imn_file, config_filepath, valinst=False):
    config.config.imunes_filename = imn_file
    config.config.test_config_filename = config_filepath    
    test_config = None


    ## Try parsing the config file
    try:
        test_config = util.read_JSON_from_file(config_filepath)
    except FileNotFoundError:
        print(f"Error: Config file '{config_filepath}' not found.")
        exit(1)
    except json.JSONDecodeError:
        print(f"Error: Config file '{config_filepath}' is not a valid JSON file.")
        exit(1)

    ## Check nodes the framework will connect to even exist in the IMUNES file
    missing = util.nodes_exist(imn_file, config_filepath) if imn_file else None
    if missing:
        print(
            "You have the following nodes specified in the test file that are not found in the IMUNES simulation:",
            ", ".join(sorted(missing)),
        )
        exit(1)

    ## Run each test, one after another
    failures = 0
    for test in test_config["tests"]:
        status, output = await run_single_test(test)
        print(output)
        if status:
            logger.debug(f'Test {test["name"]} successful')
            continue
        else:
            logger.debug(f'Test {test["name"]} failed')
        failures += 1

    logger.debug(f"Tests finished with {failures} failures")


    # if verbose: # don't print it.. clutter
    #     print(stop_output)


    if not valinst:
        print()  # just a newline
        print(
            util.format_end_status(
                f"{len(test_config['tests']) - failures}/{len(test_config['tests'])} tests successful",
                failures == 0,
            )
        )

    return failures


async def run_single_test(test):
    strategy_type = test["type"]
    strategy_module = importlib.import_module(f"strategies.{strategy_type}")
    strategy_function = getattr(strategy_module, strategy_type)

    try:
        status, output = await strategy_function(test)
    except util.SimulationStartError:
        print(f'Could not run test: {test["name"]}')
        raise
    except util.SimulationWarnings as warnings:
        status = False
        output = util.format_output_frame(str(warnings))
        output += util.format_fail_test('Simulation started with warnings, test not run')
        if not config.config.VERBOSE:
            output += ' (use -v to see the whole IMUNES output)'
    return status, f'\nRunning {test["name"]}\n' + output
    # return status, output



if __name__ == "__main__":
    log_to_file = True
    logger.debug("Program started")
    logger.debug("Parsing arguments")
    parser = argparse.ArgumentParser(
    description="Run framework with specified arguments."
)
    # Make these optional by setting nargs='?' and a default of None.
    parser.add_argument("imn_file", nargs="?", default=None, help="Path to the imunes scheme, leave out if no test needs a simulation")
    parser.add_argument("config_file", nargs="?", default=None, help="Path to the JSON config file defining the tests")

    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose mode")
    parser.add_argument("-t", "--timeit", action="store_true", help="Time the execution")
    parser.add_argument("-a", "--validate-installation", action="store_true",
                        help="Validate imunes installation itself running all in tests/")

    args = parser.parse_args()

    # Validate mutually exclusive modes:
    if args.validate_installation and (args.imn_file is not None or args.config_file is not None):
        parser.error("When using -a (--validate--installation), do not provide imn_file or config_file.")

    if not args.validate_installation:
        if args.imn_file is None:
            parser.error("Either provide config_file (and imn_file, if the tests need a simulation), or use -a (--validate-installation).")
        if args.config_file is None: # only one file given, that's the config
            if args.imn_file.endswith('.imn'):
                parser.error("config_file is missing.")
            args.imn_file, args.config_file = None, args.imn_file
    
    if args.timeit:
        start = time.time()

    logger.debug("Starting main function")
    
    interrupt.install()
    failures = None
    try:
        failures = asyncio.run(
            main(
                args.imn_file,
                args.config_file,
                args.verbose,
                args.validate_installation,
            )
        )

    except KeyboardInterrupt:
        logger.debug('Interrupted')
        failures = interrupt.exit_code()

    except util.SimulationStartError: # already printed why, a stacktrace doesn't help here
        failures = 127

    except Exception as e:
        print(traceback.format_exc())
        # print(f'Uncaught Exception: {e}')
        print(f'Stopping all started experiments')
        failures = 127

    finally:
        try:
            if not interrupt.quit_now():
                asyncio.run(util.stop_all_ran_sims())
        except KeyboardInterrupt:
            failures = interrupt.exit_code()
        if config.state.all_eids:
            print(f"Simulations that might still be running: {', '.join(config.state.all_eids)}")
        if config.state.sim_starting:
            print("A simulation is still starting in the background, wait for it to show up in himage -l")
        if config.state.all_eids or config.state.sim_starting:
            print("List simulations with: himage -l, stop them with: imunes -b -e <id>")
        if args.timeit:
            end = time.time()
            print(f"Execution time: {end - start} seconds")
            logger.info(f"Validator finished in {end - start} seconds")
    
    sys.exit(failures if failures is not None else 0)