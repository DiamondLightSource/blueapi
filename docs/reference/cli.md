# Command-Line Interface

Full reference for the CLI:

Options for each command can also be set via environment variables to avoid them
having to be set for every call. The variable to set should be `BLUEAPI`
followed by the name of each subcommand, and then the name of the option all
made upper-case and joined with underscores. For example, to set the `--output`
option to the `controller` subcommand to 'full', you would need to set the
environment variable `BLUEAPI_CONTROLLER_OUTPUT=full`.

```{eval-rst}
.. click:: blueapi.cli:main
   :prog: blueapi
   :show-nested:
```
Below are the plans available to be run from the blueapi cli. Note: Instead of dodal wrapped plan stubs, Bluesky plan stubs are included by default. This means that for plan stubs like abs_set and rel_setm, wait = False (as per the Bluesky default). 

```blueapi controller plans``` gives:
```
abs_set
    Set a value. Optionally, wait for it to complete before continuing.
    Args
      obj=bluesky.protocols.Movable (Required)
      args=[Any]
      group=Any
      wait=boolean
      kwargs=object
rel_set
    Set a value relative to current value. Optionally, wait before continuing.
    Args
      obj=bluesky.protocols.Movable (Required)
      args=[Any]
      group=Any
      wait=boolean
      kwargs=object
mv
    Move one or more devices to a setpoint. Wait for all to complete.
    Args
      args=[Any]
      group=Any
      timeout=number
      kwargs=object
mvr
    Move one or more devices to a relative setpoint. Wait for all to complete.
    Args
      args=[Any]
      group=Any
      timeout=number
      kwargs=object
rd
    Reads a single-value non-triggered object
    Args
      obj=bluesky.protocols.Readable (Required)
      default_value=Any
read
    Read from devices and add to the current bundle of readings.
    Args
      objs=[bluesky.protocols.Readable]
stop
    Stop a device.
    Args
      obj=bluesky.protocols.Stoppable (Required)
sleep
    Tell the RunEngine to sleep, while asynchronously doing other processing.
    Args
      time=number (Required)
wait
    Wait for all statuses in a group to report being finished.
    Args
      group=Any
      timeout=number
      error_on_timeout=boolean
      watch=[string]
locate
    Locate some Movables in parallel and return their locations by name.
    Args
      objs=[bluesky.protocols.Locatable]
      squeeze=boolean
loc
    Locate a Movable and return its location.
    Args
      obj=bluesky.protocols.Locatable (Required)
count
    Reads from a number of devices.
    Args
      detectors=[Any] (Required)
      num=integer
      delay=number | [number]
      metadata=object
list_grid_rscan
    Scan independent trajectories, relative to current positions.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      snake_axes=boolean
      metadata=object
list_grid_scan
    Scan independent trajectories.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      snake_axes=boolean
      metadata=object
list_rscan
    Scan concurrent trajector(y/ies), relative to current position.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      metadata=object
list_scan
    Scan concurrent single or multi-motor trajector(y/ies).
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      metadata=object
num_grid_rscan
    Scan independent trajectories, relative to current positions.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      snake_axes=[Any] | boolean
      metadata=object
num_grid_scan
    Scan independent multi-motor trajectories.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      snake_axes=[Any] | boolean
      metadata=object
num_rscan
    Scan concurrent trajector(y/ies), relative to current position(s).
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      num=integer
      metadata=object
num_scan
    Scan concurrent single or multi-motor trajector(y/ies).
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      num=integer (Required)
      metadata=object
spec_scan
    Generic plan for reading `detectors` at every point of a ScanSpec `Spec`.
    A `Spec` is an N-dimensional path.
    Args
      detectors=[bluesky.protocols.Readable] (Required)
      spec=Any (Required)
      metadata=object
step_grid_rscan
    Scan independent trajectories with specified step size, relative to position.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      snake_axes=boolean
      metadata=object
step_grid_scan
    Scan independent trajectories with specified step size.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      snake_axes=boolean
      metadata=object
step_rscan
    Scan concurrent trajectories with specified step size, relative to position.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      metadata=object
step_scan
    Scan concurrent trajectories with specified step size.
    Args
      detectors=[Any] (Required)
      params=[array] (Required)
      metadata=object
```
