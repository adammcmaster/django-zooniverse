import concurrent.futures
from itertools import cycle

from astropy import units
from astropy.coordinates import SkyCoord

from lightkurve.io.tess import read_tess_lightcurve

import json
import io
import numpy
import requests
import time

from pandas.api.types import is_list_like

from django_zooniverse.client import Subject, project, network_retry
from django_zooniverse.downsample import aggregate_downsample


class TESSDataManager(object):
    SECTOR_SOURCES = {
        "56": "https://archive.stsci.edu/hlsps/tess-spoc/download_scripts/hlsp_tess-spoc_tess_phot_s0056_tess_v1_dl-lc.sh",
    }

    min_split_lc_len = 100

    GLYPHS = (
        ("white", "circle"),
        ("red", "square"),
    )

    @classmethod
    def fetch_data(cls, data_uri):
        max_attempts = 5
        try:
            for attempt in range(max_attempts):
                try:
                    ts = read_tess_lightcurve(data_uri)
                except TimeoutError as e:
                    if attempt == max_attempts - 1:
                        raise e
                    time.sleep(60 * attempt)
                    continue
                break
        except (FileNotFoundError, ValueError, TypeError):
            return None
        # Trim the first few hours from the start as loads of SPOC light curves seem to start with spurious peaks
        ts = ts[ts["time"] > ts["time"][0] + 3 * units.hour]
        return ts

    @classmethod
    def generate_subjects(cls, data_uris):
        for data_uri in data_uris:
            lc = cls.fetch_data(data_uri)
            for split_size, bin_size, big_bin_size in (
                (2 * units.day, 10 * units.minute, 160 * units.minute),
                (7 * units.day, 35 * units.minute, 560 * units.minute),
                (28 * units.day, 140 * units.minute, 2240 * units.minute),
            ):
                for split_lc in cls.split_lightcurve(lc, split_size=split_size):
                    if not cls.lightcurve_valid(split_lc):
                        continue
                    lc_json = cls.lightcurve_to_json_file(
                        split_lc, time_bin_size=(bin_size, big_bin_size)
                    )
                    subject = cls.subject_creator(
                        lc_json,
                        metadata={
                            "split_size": split_size.to(units.day).value,
                            "bin_size": bin_size.to(units.minute).value,
                        },
                    )

                    yield (
                        cls.target_name(lc),
                        cls.target_coords(lc),
                        data_uri,
                        subject,
                    )

    @classmethod
    def get_data_uris_for_sequence(cls, seq):
        source_script = requests.get(cls.SECTOR_SOURCES[seq])
        return [
            str(l).split(" ")[7].replace("'", "").replace('"', "")
            for l in source_script.content.splitlines()[1:]
        ]

    @classmethod
    def downsample_lightcurve(cls, lc, time_bin_size):
        wa = WeightedAverage(lc["flux_err"].value)

        max_attempts = 2

        # aggregate_downsample fails if two data points have the same timestamp AND that timestamp
        # happens to fall on the boundary between bins. Work around it by starting the bins a second
        # earlier.
        for attempt in range(max_attempts):
            try:
                ts = aggregate_downsample(
                    lc,
                    time_bin_size=time_bin_size,
                    time_bin_start=lc.time[0] - attempt * units.second,
                    default_aggregate_func=wa.avg,
                    aggregate_func={
                        "flux_err": wa.errs,
                    },
                )
                break
            except ValueError:
                if attempt == max_attempts - 1:
                    raise

        ts["time"] = ts.time_bin_center
        return ts

    @classmethod
    def lightcurve_to_json(cls, lc, time_bin_size=None, downsample=True):
        if time_bin_size is None:
            downsample = False
        elif not is_list_like(time_bin_size):
            time_bin_size = (time_bin_size,)

        lcs = []
        json_data = []

        if downsample:
            for t in time_bin_size:
                lcs.append(cls.downsample_lightcurve(lc, time_bin_size=t))
        else:
            lcs.append(lc)

        for lc, (color, glyph) in zip(lcs, cycle(cls.GLYPHS)):
            if lc.mask is not None:
                ts_rows = lc[~lc.mask["flux"]]
            else:
                ts_rows = lc

            json_data.append(
                {
                    "seriesData": [
                        {"x": row["time"].jd, "y": float(row["flux"].value)}
                        for row in ts_rows
                        if not numpy.isnan(row["flux"].value)
                    ],
                    "seriesOptions": {
                        "color": color,
                        "glyph": glyph,
                        "label": "Lightcurve",
                    },
                }
            )

        return json.dumps({"data": json_data})

    @classmethod
    def lightcurve_to_json_file(cls, *args, **kwargs):
        lc = cls.lightcurve_to_json(*args, **kwargs)
        f = io.StringIO()
        f.write(lc)
        f.seek(0)
        return f

    @classmethod
    def lightcurve_valid(cls, lc):
        return len(lc) >= cls.min_split_lc_len

    @classmethod
    def split_lightcurve(cls, lc, split_size=2 * units.day):
        split_size = split_size.to(units.day).value

        indices = numpy.arange(
            lc[0]["time"].value,
            lc[-1]["time"].value + 1,
            step=split_size,
        )
        for i in range(len(indices) - 1):
            new_lc = lc[
                (lc["time"].value >= indices[i]) & (lc["time"].value <= indices[i + 1])
            ]
            if len(new_lc[~numpy.isnan(new_lc["flux"])]) > 0:
                yield new_lc

    @classmethod
    def subject_creator(cls, lc_json, metadata):
        subject = Subject()
        subject.links.project = project
        subject.add_location(
            lc_json,
            media_type="application/json",
        )

        subject.metadata.update(metadata)
        network_retry(subject.save)
        return subject

    @classmethod
    def target_name(cls, lc):
        return lc.meta["LABEL"]

    @classmethod
    def target_coords(cls, lc):
        return SkyCoord(lc.meta["RA_OBJ"], lc.meta["DEC_OBJ"], unit=units.deg)


class WeightedAverage(object):
    def __init__(self, uncertainties):
        self.weights = 1 / uncertainties**2
        self.idx = 0

    def update_idx(func):
        def _f(self, x):
            if numpy.ndim(x) == 0:
                x = numpy.array([x])
            if self.idx >= len(self.weights):
                # When we move to the next column
                self.idx = 0
            new_idx = self.idx + len(x)
            r = func(self, x)
            self.idx = new_idx
            return r

        return _f

    def _get_weights(self, x):
        return self.weights[self.idx : self.idx + len(x)]

    @update_idx
    def avg(self, x):
        return numpy.average(x, weights=numpy.nan_to_num(self._get_weights(x), nan=1.0))

    @update_idx
    def errs(self, x):
        # Based on this random blog https://lookingatnothing.com/index.php/archives/2650
        weights = self._get_weights(x)
        sum_weights = numpy.sum(weights)
        return numpy.sqrt(sum_weights) / sum_weights
