# -- OpenCV build stage
FROM osgeo/grass-gis:main-ubuntu_wxgui AS opencv-build
# use a Python venv for pip3 install
# hadolint ignore=DL3008
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends --no-install-suggests python3-venv pandoc \
    && apt-get clean all \
    && rm -rf /var/lib/apt/lists/*
RUN /usr/bin/python3 -m venv --system-site-packages /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
# hadolint ignore=DL3013
RUN python3 -m ensurepip && pip3 install --no-cache-dir --upgrade pip pep517 wheel

# Install external dependencies:
# albumentations requires opencv, which itself installs ffmpeg
# but ffmpeg contains vulnerabilites and is not needed
# thus install with --no-binary (i.e. no precompiled wheel, but from source)
# and disable ffmpeg in the build
# NOTE: need pinned numpy version (1.26.4, to be compatible with pytorch_lightning/torch)
#       thus also pin version for opencv-python-headless with last
#       compatible numpy 1.x version
#       (otherwise no-binary build of opencv-python-headless
#        will be overwritten with numpy 1.x wheel and break the build)
# NOTE: for installation of OpenCV 4.11 certain scikit-build with cmake needed
#       thus first explicitly install it
ENV ENABLE_HEADLESS=1 CMAKE_ARGS="-DWITH_FFMPEG=OFF"
# hadolint ignore=DL3013
RUN pip3 install --no-cache-dir "scikit-build<0.19" cmake setuptools wheel numpy==1.26.4 \
 && pip3 wheel --no-cache-dir --no-build-isolation --no-deps -w  /wheels \
    --no-binary opencv-python-headless opencv-python-headless==4.11.0.86

# -- Main RVR image
FROM osgeo/grass-gis:main-ubuntu_wxgui

# copy multi-stage created wheel
COPY --from=opencv-build /wheels /wheels

# Version of GRASS GIS Addons
ENV V_ALKIS_BUILDINGS_IMPORT_VERSION 1.1.0
ENV M_NEURAL_NETWORK_VERSION 3.1.0

# is this needed or already set in the base image?
# --->
SHELL ["/bin/bash", "-c"]
# set SHELL var to avoid /bin/sh fallback in interactive GRASS GIS sessions
ENV SHELL /bin/bash
ENV LC_ALL "en_US.UTF-8"
ENV GRASS_SKIP_MAPSET_OWNER_CHECK 1

# https://proj.org/usage/environmentvars.html#envvar-PROJ_NETWORK
ENV PROJ_NETWORK=ON
# <---

# use a Python venv for pip3 install
# hadolint ignore=DL3008
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends --no-install-suggests python3-venv pandoc \
    && apt-get clean all \
    && rm -rf /var/lib/apt/lists/*
RUN /usr/bin/python3 -m venv --system-site-packages /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
# hadolint ignore=DL3013
RUN python3 -m ensurepip && pip3 install --no-cache-dir --upgrade pip pep517 wheel

# set GRASS_ADDON_BASE
ENV GRASS_ADDON_BASE=/usr/local/grass

# install external dependencies
# opencv-python-headless is installed from the wheel created in the first stage
# hadolint ignore=DL3013
RUN pip3 install --no-cache-dir /wheels/opencv_python_headless-*.whl
# do not use scikit-learn >=1.6 because it introduced breaking changes incompatible with r.learn.ml2
# hadolint ignore=DL3013
RUN pip3 install --no-cache-dir py7zr tqdm requests psutil "scikit-learn==1.5.2" pyproj pandas grass-gis-helpers
# for NN usage
# hadolint ignore=DL3013
RUN pip3 install --no-cache-dir albumentations torch pytorch-lightning segmentation_models.pytorch matplotlib
# Note: already installed above with opencv-wheel-build
# # Downgrade numpy (to be compatible with pytorch_lightning/torch)
# RUN pip3 install numpy==1.26.4

# install official addons
RUN grass --tmp-project EPSG:4326 --exec g.extension r.mapcalc.tiled -s
RUN grass --tmp-project EPSG:4326 --exec g.extension v.centerpoint -s
RUN grass --tmp-project EPSG:4326 --exec g.extension r.learn.ml2 -s

# install addons from mundialis
RUN wget -q https://github.com/mundialis/v.alkis.buildings.import/archive/refs/tags/${V_ALKIS_BUILDINGS_IMPORT_VERSION}.zip \
    && grass --tmp-project EPSG:4326 --exec g.extension v.alkis.buildings.import url=${V_ALKIS_BUILDINGS_IMPORT_VERSION}.zip -s \
    && rm ${V_ALKIS_BUILDINGS_IMPORT_VERSION}.zip

RUN grass --tmp-project EPSG:4326 --exec g.extension m.neural_network url=https://github.com/mundialis/m.neural_network branch=${M_NEURAL_NETWORK_VERSION} -s

RUN grass --tmp-project EPSG:4326 --exec g.extension v.out.geojson url=https://github.com/mundialis/v.out.geojson -s

# install RVR-specific GRASS GIS addons
COPY grass-gis-addons /src/grass-gis-addons

RUN grass --tmp-project EPSG:4326 --exec g.extension r.import.dtm_nrw url=/src/grass-gis-addons/r.import.dtm_nrw -s
RUN grass --tmp-project EPSG:4326 --exec g.extension r.in.pdal.worker url=/src/grass-gis-addons/r.in.pdal.worker -s
RUN grass --tmp-project EPSG:4326 --exec g.extension r.import.ndsm_nrw url=/src/grass-gis-addons/r.import.ndsm_nrw -s
RUN grass --tmp-project EPSG:4326 --exec g.extension m.import.rvr url=/src/grass-gis-addons/m.import.rvr -s
RUN grass --tmp-project EPSG:4326 --exec g.extension m.analyse.trees url=/src/grass-gis-addons/m.analyse.trees -s
RUN grass --tmp-project EPSG:4326 --exec g.extension m.analyse.buildings url=/src/grass-gis-addons/m.analyse.buildings -s
RUN grass --tmp-project EPSG:4326 --exec g.extension r.dem.import url=https://github.com/mundialis/r.dem.import -s
