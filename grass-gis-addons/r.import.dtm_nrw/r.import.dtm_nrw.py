#!/usr/bin/env python3

############################################################################
#
# MODULE:       r.import.dtm_nrw
#
# AUTHOR(S):    Guido Riembauer and Anika Weinmann
#
# PURPOSE:      downloads and imports the NRW digital terrain model (DTM) 1m
#               into the current mapset.
#
#
# COPYRIGHT:	(C) 2021-2023 by mundialis GmbH & Co. KG and the GRASS Development Team
#
# 		This program is free software under the GNU General Public
# 		License (>=v2). Read the file COPYING that comes with GRASS
# 		for details.
#
#############################################################################

# %Module
# % description: Downloads and imports the NRW digital terrain model (DTM) 1m into the current mapset.
# % keyword: raster
# % keyword: import
# % keyword: digital elevation model
# %end

# %option G_OPT_M_DIR
# % key: directory
# % required: no
# % multiple: no
# % label: Directory path where to download and temporarily store the digital terrain model (DTM) data. If not set, the data will be downloaded to a temporary directory. The downloaded data will be removed after the import.
# %end

# %option G_OPT_MEMORYMB
# %end

# %option G_OPT_R_OUTPUT
# % key: output
# % type: string
# % required: yes
# % multiple: no
# % description: Name of output digital terrain model (DTM) raster map
# % guisection: Output
# %end

import atexit
import os
import pathlib
import gzip
from itertools import product
import shutil
from pyproj import Transformer
import requests
import psutil
from tqdm import tqdm
import grass.script as grass

# initialize global vars
TMPLOC = None
SRCGISRC = None
TGTGISRC = None
GISDBASE = None
rm_vectors = []
rm_rasters = []
old_region = None
rm_files = []
rm_folders = []

dtm_res = 1


def cleanup():
    """Remove temporary data, location, files and folders and restore the
    original region
    """
    if TGTGISRC:
        os.environ["GISRC"] = str(TGTGISRC)
    # remove temp location
    if TMPLOC:
        grass.try_rmdir(os.path.join(GISDBASE, TMPLOC))
    if SRCGISRC:
        grass.try_remove(SRCGISRC)
    with pathlib.Path(os.devnull).open("w", encoding="utf-8") as nuldev:
        kwargs = {"flags": "f", "quiet": True, "stderr": nuldev}
        for rmv in rm_vectors:
            if grass.find_file(name=rmv, element="vector")["file"]:
                grass.run_command(
                    "g.remove",
                    type="vector",
                    name=rmv,
                    **kwargs,
                )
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
    for rmfile in rm_files:
        try:
            pathlib.Path(rmfile).unlink()
        except Exception as e:
            grass.warning(_(f"Cannot remove file <{rmfile}>: {e}"))
    for folder in rm_folders:
        if pathlib.Path(folder).is_dir():
            try:
                shutil.rmtree(folder)
            except Exception as e:
                grass.warning(_(f"Cannot remove dir <{folder}>: {e}"))


def freeRAM(unit, percent=100):
    """The function gives the amount of the percentages of the installed RAM.
    Args:
        unit(string): 'GB' or 'MB'
        percent(int): number of percent which should be used of the free RAM
                      default 100%
    Returns:
        memory_MB_percent/memory_GB_percent(int): percent of the free RAM in
                                                  MB or GB

    """
    # use psutil cause of alpine busybox free version for RAM/SWAP usage
    mem_available = psutil.virtual_memory().available
    swap_free = psutil.swap_memory().free
    memory_gb = (mem_available + swap_free) / 1024.0**3
    memory_mb = (mem_available + swap_free) / 1024.0**2

    if unit == "MB":
        memory_mb_percent = memory_mb * percent / 100.0
        return round(memory_mb_percent)
    if unit == "GB":
        memory_gb_percent = memory_gb * percent / 100.0
        return round(memory_gb_percent)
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


def transform_coord(x, y, from_epsg, to_epsg):
    """Transform a coordinate from one coordinate reference system to another
    Args:
        x (float): the x coordinate (easting or longitude) in the source
            reference system
        y (float): the y coordinate (northing or latitude) in the source
            reference system
        from_epsg (int or str): the EPSG code of the source reference system
        to_epsg (int or str): the EPSG code of the target reference system
    Return:
        coordinates (tuple): tuple with the transformed x and y coordinates
            (float)
    """
    transformer = Transformer.from_crs(
        f"epsg:{from_epsg}",
        f"epsg:{to_epsg}",
        always_xy=True,
    )
    return transformer.transform(x, y)


def get_required_tiles():
    """Determine the names of the 1 x 1 km DTM tiles that cover the current
    region
    Reads the current computational region and, if the location is not in
    EPSG:25832 (ETRS89 / UTM zone 32N), transforms its lower left and upper
    right corner to EPSG:25832. The tiles are named after their lower left
    corner in kilometers, e.g. dgm1_32_<easting km>_<northing km>_1_nw.xyz.gz.
    Args:
        None, the region and projection are read from the current GRASS
        location and region
    Return:
        required_tiles (list): list with the file names (str) of all tiles
            that intersect the region
    """
    # tiles are of 1 * 1 km size
    # the tilename is defined by the lower left corner
    region_dict = grass.parse_command("g.region", flags="g")
    north_raw = region_dict["n"]
    south_raw = region_dict["s"]
    west_raw = region_dict["w"]
    east_raw = region_dict["e"]
    # get projection of current location
    proj = grass.parse_command("g.proj", flags="g")
    epsg = proj["epsg"] if "epsg" in proj else proj["srid"].split("EPSG:")[1]
    if epsg == "25832":
        north = north_raw
        south = south_raw
        west = west_raw
        east = east_raw
        lowerleft = (float(west), float(south))
        upperright = (float(east), float(north))
    else:
        lowerleft = transform_coord(west_raw, south_raw, epsg, "25832")
        upperright = transform_coord(east_raw, north_raw, epsg, "25832")

    required_ns_tiles = list(
        range(int(lowerleft[1] / 1000), int(upperright[1] / 1000) + 1, 1),
    )
    required_ew_tiles = list(
        range(int(lowerleft[0] / 1000), int(upperright[0] / 1000) + 1, 1),
    )
    required_tiles_raw = list(product(required_ew_tiles, required_ns_tiles))
    required_tiles = []
    for tile in required_tiles_raw:
        tilename = f"dgm1_32_{tile[0]}_{tile[1]}_1_nw.xyz.gz"
        required_tiles.append(tilename)
    return required_tiles


def createTMPlocation(epsg=4326):
    """Create a temporary location with the given EPSG code and switch to it
    Creates a temporary GISRC file (SRCGISRC) and a temporary location named
    temp_import_location_<pid> (TMPLOC) in GISDBASE with g.proj, then sets the
    GISRC environment variable so that the following GRASS commands run in the
    new location. The projection of the new location is checked afterwards.
    The location and the GISRC file are removed in cleanup().
    Args:
        epsg (int): the EPSG code of the temporary location. Default is 4326
    Return:
        None, the global variables TMPLOC and SRCGISRC are set and the
        environment variable GISRC points to the temporary location
    """
    global TMPLOC, SRCGISRC
    SRCGISRC = grass.tempfile()
    TMPLOC = "temp_import_location_" + str(os.getpid())
    with pathlib.Path(SRCGISRC).open("w", encoding="utf-8") as f:
        f.write("MAPSET: PERMANENT\n")
        f.write(f"GISDBASE: {GISDBASE}\n")
        f.write(f"LOCATION_NAME: {TMPLOC}\n")
        f.write("GUI: text\n")

    proj_test = grass.parse_command("g.proj", flags="g")
    if "epsg" in proj_test:
        epsg_arg = {"epsg": epsg}
    else:
        epsg_arg = {"srid": f"EPSG:{epsg}"}
    # create temp location from input without import
    grass.verbose(_("Creating temporary location with EPSG:%d...") % epsg)
    grass.run_command(
        "g.proj",
        flags="c",
        location=TMPLOC,
        quiet=True,
        **epsg_arg,
    )

    # switch to temp location
    os.environ["GISRC"] = str(SRCGISRC)
    proj = grass.parse_command("g.proj", flags="g")
    if "epsg" in proj:
        new_epsg = proj["epsg"]
    else:
        new_epsg = proj["srid"].split("EPSG:")[1]
    if new_epsg != str(epsg):
        grass.fatal("Creation of temporary location failed!")


def get_actual_location():
    """Get the current location and mapset and save the GISRC and GISDBASE
    Reads the current GRASS environment and stores the GRASS database
    directory in GISDBASE and the path of the current GISRC file in TGTGISRC,
    so that cleanup() can switch back to the original environment after work
    in a temporary location.
    Args:
        None
    Return:
        tgtloc (str): the name of the current location
        tgtmapset (str): the name of the current mapset
    """
    global TGTGISRC, GISDBASE
    grassenv = grass.gisenv()
    tgtloc = grassenv["LOCATION_NAME"]
    tgtmapset = grassenv["MAPSET"]
    GISDBASE = grassenv["GISDBASE"]
    TGTGISRC = os.environ["GISRC"]
    return tgtloc, tgtmapset


def main():
    """Main function of r.import.dtm_nrw"""
    global old_region
    # save old region
    old_region = f"saved_region_{os.getpid()}"
    grass.run_command("g.region", save=old_region)
    if options["directory"]:
        download_dir = options["directory"]
        if not pathlib.Path(download_dir).is_dir():
            pathlib.Path(download_dir).mkdir(parents=True)
    else:
        download_dir = grass.tempdir()
        rm_folders.append(download_dir)
    required_tiles = get_required_tiles()
    baseurl = (
        "https://www.opengeodata.nrw.de/produkte/geobasis/hm/"
        "dgm1_xyz/dgm1_xyz/"
    )
    # check if tiles exist
    dl_urls = []
    local_paths = []
    grass.message(_("Verifying URLS and Downloading Tiles..."))
    for tile in tqdm(required_tiles):
        dl_url = os.path.join(baseurl, tile)
        response = requests.get(dl_url)
        if response.status_code != 200:
            grass.warning(
                _(
                    "Tile {} is not available. The region is"
                    " probably partially outside of NRW.",
                ).format(tile),
            )
        else:
            dl_urls.append((tile, dl_url))
            dl_target = os.path.join(download_dir, tile)
            rm_files.append(dl_target)
            try:
                with pathlib.Path(dl_target).open("wb", encoding="utf-8") as f:
                    f.write(response.content)
                local_paths.append((tile, dl_target))
            except Exception as e:
                grass.fatal(
                    _("There was a problem downloading {}: {}").format(
                        dl_url,
                        e,
                    ),
                )
    if len(dl_urls) == 0:
        grass.fatal(_("No valid tiles found."))
    # create temp import location if the current location is not 25832
    # save current region as vector
    region_vect = f"tmp_region_vect_{os.getpid()}"
    rm_vectors.append(region_vect)
    grass.run_command("v.in.region", output=region_vect, quiet=True)
    # get projection of current location
    proj = grass.parse_command("g.proj", flags="g")
    epsg = proj["epsg"] if "epsg" in proj else proj["srid"].split("EPSG:")[1]
    reproject = False
    if epsg != "25832":
        reproject = True
        # get actual location, mapset, ...
        tgtloc, tgtmapset = get_actual_location()
        createTMPlocation(25832)
        grass.run_command(
            "v.proj",
            location=tgtloc,
            mapset=tgtmapset,
            input=region_vect,
            output=region_vect,
            quiet=True,
        )

    raster_maps = []
    grass.message(_("\nImporting data..."))
    for path_tuple in local_paths:
        path = path_tuple[1]
        basename = pathlib.Path(path).stem.split(".xyz")[0]
        raster_maps.append(basename)
        rm_rasters.append(basename)
        with gzip.open(path, "rb") as file:
            file_content = file.read()
        region_proc = grass.start_command(
            "r.in.xyz",
            output="dummy",
            input="-",
            flags="sg",
            separator="space",
            stdin=grass.PIPE,
            stdout=grass.PIPE,
        )
        region_proc.stdin.write(file_content)
        stdout = region_proc.communicate()[0].decode("ascii")
        region_proc.stdin.close()
        region_proc.wait()
        arglist = stdout.split(" ")
        dtm_res_h = dtm_res / 2.0
        north = (
            float(
                next(item for item in arglist if "n=" in item).replace(
                    "n=",
                    "",
                ),
            )
            + dtm_res_h
        )
        south = (
            float(
                next(item for item in arglist if "s=" in item).replace(
                    "s=",
                    "",
                ),
            )
            - dtm_res_h
        )
        west = (
            float(
                next(item for item in arglist if "w=" in item).replace(
                    "w=",
                    "",
                ),
            )
            - dtm_res_h
        )
        east = (
            float(
                next(item for item in arglist if "e=" in item).replace(
                    "e=",
                    "",
                ),
            )
            + dtm_res_h
        )
        grass.run_command(
            "g.region",
            n=north,
            s=south,
            w=west,
            e=east,
            res=dtm_res,
        )
        import_proc = grass.feed_command(
            "r.in.xyz",
            output=basename,
            input="-",
            method="mean",
            separator="space",
            quiet=True,
        )
        import_proc.stdin.write(file_content)
        import_proc.stdin.close()
        import_proc.wait()
        grass.run_command(
            "g.region",
            n=f"n+{dtm_res_h}",
            s=f"s+{dtm_res_h}",
            w=f"w+{dtm_res_h}",
            e=f"e+{dtm_res_h}",
            res=dtm_res,
        )
        grass.run_command("r.region", map=basename, flags="c")
    grass.message(_("Patching tiles together..."))
    grass.run_command("g.region", vector=region_vect, res=1, quiet=True)
    if len(raster_maps) > 1:
        grass.run_command(
            "r.patch",
            input=",".join(raster_maps),
            output=options["output"],
        )
    else:
        grass.run_command(
            "g.rename",
            raster=f"{raster_maps[0]},{options['output']}",
        )
    if reproject is True:
        test_memory()
        # switch to target location
        os.environ["GISRC"] = str(TGTGISRC)
        grass.run_command("g.region", region=old_region, quiet=True)
        grass.run_command(
            "r.proj",
            location=TMPLOC,
            mapset="PERMANENT",
            input=options["output"],
            output=options["output"],
            memory=options["memory"],
            resolution=1.0,
            method="bilinear",
            quiet=True,
        )

    grass.message(
        _("Created output dtm raster map <{}>").format(options["output"]),
    )


if __name__ == "__main__":
    options, flags = grass.parser()
    atexit.register(cleanup)
    main()
