#!/usr/bin/env python3

############################################################################
#
# MODULE:       r.import.ndsm_nrw
#
# AUTHOR(S):    Guido Riembauer and Anika Weinmann
#
# PURPOSE:      calculates nDSM from DSM and digital terrain model (DTM) data
#
#
# COPYRIGHT:	(C) 2021-2023 by mundialis and the GRASS Development Team
#
# 		This program is free software under the GNU General Public
# 		License (>=v2). Read the file COPYING that comes with GRASS
# 		for details.
#
#############################################################################

# %Module
# % description: Calculates nDSM from DSM and digital terrain model (DTM) data.
# % keyword: raster
# % keyword: import
# % keyword: digital elevation model
# % keyword: digital surface model
# %end

# %option G_OPT_M_DIR
# % key: directory
# % required: no
# % multiple: no
# % label: Directory path where to download and temporarily store the DTM data. If not set, the data will be downloaded to a temporary directory. The downloaded data will be removed after the import.
# %end

# %option G_OPT_MEMORYMB
# %end

# %option G_OPT_R_INPUT
# % key: dsm
# % type: string
# % required: yes
# % multiple: no
# % description: Name of input DSM raster map
# % guisection: Input
# %end

# %option G_OPT_R_OUTPUT
# % key: output_ndsm
# % type: string
# % required: yes
# % multiple: no
# % description: Name for output nDSM raster map
# % guisection: Output
# %end

# %option G_OPT_R_INPUT
# % key: dtm
# % type: string
# % required: no
# % multiple: no
# % description: Name of input DTM map. If none is defined, NRW DTM is downloaded automatically
# % guisection: Input
# %end

# %option G_OPT_R_OUTPUT
# % key: output_dtm
# % type: string
# % required: no
# % multiple: no
# % description: Name for output DTM raster map
# % guisection: Output
# %end

import atexit
import os
import pathlib
import psutil
import grass.script as grass

# initialize global vars
rm_rasters = []
old_region = None


def cleanup():
    """Remove temporary data and restore the original region"""
    with pathlib.Path(os.devnull).open("w", encoding="utf-8") as nuldev:
        kwargs = {"flags": "f", "quiet": True, "stderr": nuldev}
        for rmrast in rm_rasters:
            if grass.find_file(name=rmrast, element="cell")["file"]:
                grass.run_command(
                    "g.remove",
                    type="raster",
                    name=rmrast,
                    **kwargs,
                )
        if old_region:
            grass.run_command("g.region", region=old_region)
            grass.run_command(
                "g.remove",
                type="region",
                name=old_region,
                **kwargs,
            )


def freeRAM(unit, percent=100):
    """The function gives the amount of the percentages of the installed RAM.
    Args:
        unit(string): 'GB' or 'MB'
        percent(int): number of percent which should be used of the free RAM
                      default 100%
    Returns:
        memory_mb_percent/memory_gb_percent(int): percent of the free RAM in
                                                  MB or GB

    """
    # use psutil cause of alpine busybox free version for RAM/SWAP usage
    mem_available = psutil.virtual_memory().available
    swap_free = psutil.swap_memory().free
    memory_mb = (mem_available + swap_free) / 1024.0**3
    memory_mb = (mem_available + swap_free) / 1024.0**2

    if unit in {"MB", "GB"}:
        memory_mb_percent = memory_mb * percent / 100.0
        return round(memory_mb_percent)
    grass.fatal(f"Memory unit <{unit}> not supported")
    return None


def test_memory():
    """Check the requested memory against the available RAM and cap it if
    necessary
    Reads the memory option and compares it with the free RAM (determined
    with freeRAM). If less RAM is available than requested, a warning is
    issued and the memory option is set to the available RAM.
    """
    # check memory
    memory = int(options["memory"])
    free_ram = freeRAM("MB", 100)
    if free_ram < memory:
        grass.warning(
            f"Using {memory} MB but only {free_ram:.0f} MB RAM available.",
        )
        options["memory"] = free_ram
        grass.warning(f"Set used memory to {free_ram:.0f} MB.")


def main():
    """Main function of r.import.ndsm_nrw"""
    global old_region
    dsm = options["dsm"]
    dtm = options["dtm"]
    if not dtm and not grass.find_program("r.import.dtm_nrw", "--help"):
        grass.fatal(
            _(
                "The 'r.import.dtm_nrw' module was not found"
                ", install it first:\ng.extension "
                "r.import.dtm_nrw url=path/to/addon",
            ),
        )

    # save old region
    old_region = f"saved_region_1_{os.getpid()}"
    grass.run_command("g.region", save=old_region)
    grass.message(_("Filling NoData areas in DSM..."))
    grass.run_command("g.region", align=dsm)
    dsm_nullsfilled = f"dsm_nullsfilled_{os.getpid()}"
    rm_rasters.append(dsm_nullsfilled)
    test_memory()
    grass.run_command(
        "r.fillnulls",
        input=dsm,
        output=dsm_nullsfilled,
        method="bilinear",
        memory=options["memory"],
        quiet=True,
    )
    # downloading and importing DTM
    if not dtm:
        grass.message(_("Retrieving NRW DTM1 data..."))
        tmp_dtm_1 = f"tmp_dtm_1_{os.getpid()}"
        rm_rasters.append(tmp_dtm_1)
        kwargs_dtm = {"output": tmp_dtm_1}
        if options["directory"]:
            kwargs_dtm["directory"] = options["directory"]
        if options["memory"]:
            kwargs_dtm["memory"] = options["memory"]
        grass.run_command("r.import.dtm_nrw", **kwargs_dtm)
    else:
        grass.message(_(f"Using raster <{options['dtm']}> as DTM data..."))
        tmp_dtm_1 = dtm
    # resampling dtm to match dsm resolution
    grass.run_command("g.region", raster=dsm_nullsfilled, quiet=True)
    if options["output_dtm"]:
        dtm_resampled = options["output_dtm"]
    else:
        dtm_resampled = f"tmp_dtm_1_resampled_{os.getpid()}"
        rm_rasters.append(dtm_resampled)
    grass.run_command(
        "r.resamp.interp",
        input=tmp_dtm_1,
        output=dtm_resampled,
        method="bilinear",
        quiet=True,
    )
    # calculate first version of ndsm
    grass.message(_("nDSM creation..."))
    ndsm_raw = f"ndsm_raw_{os.getpid()}"
    rm_rasters.append(ndsm_raw)
    grass.run_command(
        "r.mapcalc",
        expression=f"{ndsm_raw} = float({dsm_nullsfilled} - {dtm_resampled})",
        quiet=True,
    )
    # resample ndsm to match original region
    grass.run_command("g.region", region=old_region, quiet=True)
    ndsm_resampled_tmp = f"ndsm_resampled_tmp_{os.getpid()}"
    rm_rasters.append(ndsm_resampled_tmp)
    grass.run_command(
        "r.resamp.interp",
        input=ndsm_raw,
        output=ndsm_resampled_tmp,
        method="bilinear",
        quiet=True,
    )
    grass.run_command(
        "r.mapcalc",
        expression=f"{options['output_ndsm']} = float({ndsm_resampled_tmp})",
        quiet=True,
    )
    grass.message(
        _("Created nDSM raster map <{}>").format(options["output_ndsm"]),
    )


if __name__ == "__main__":
    options, flags = grass.parser()
    atexit.register(cleanup)
    main()
