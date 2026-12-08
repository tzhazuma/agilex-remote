"""Convert a licensed SMPL-H .pkl (chumpy pickle) to the .npz FlowHMR expects.

chumpy does not build on Python 3.10 + numpy 1.26, so we unpickle with a shim:
every chumpy class is mapped to a dummy that keeps its state dict; arrays are
then recovered from the `x` / `r` attributes and reshaped with `shape`.

Source file is used read-only. Output goes next to the FlowHMR checkout.
"""
import pickle
import sys

import numpy as np


class _Ch:
    """Stand-in for chumpy.Ch; keeps whatever state the pickle carries."""

    def __setstate__(self, state):
        self.__dict__.update(state)

    def __reduce__(self):
        return (_Ch, ())


class _Unpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if module.split(".")[0] == "chumpy":
            return _Ch
        return super().find_class(module, name)


def to_array(v):
    if isinstance(v, np.ndarray):
        return v
    if isinstance(v, _Ch):
        for attr in ("x", "r"):
            a = getattr(v, attr, None)
            if a is not None:
                if hasattr(a, "toarray"):
                    a = a.toarray()
                arr = np.array(a)
                shape = getattr(v, "shape", None)
                if shape is not None:
                    try:
                        arr = arr.reshape(tuple(shape))
                    except Exception:
                        pass
                return arr
        raise ValueError("chumpy object without x/r")
    if hasattr(v, "toarray"):
        return v.toarray()
    return np.array(v)


def main(src, dst):
    with open(src, "rb") as f:
        raw = _Unpickler(f).load()
    out = {}
    for key, val in raw.items():
        try:
            arr = to_array(val)
        except Exception as exc:
            print("skip %s: %r" % (key, exc))
            continue
        out[key] = arr
        print("%-14s %s %s" % (key, arr.shape, arr.dtype))
    for required in ("v_template", "shapedirs", "posedirs", "J_regressor", "weights", "f"):
        if required not in out:
            raise SystemExit("missing required field: %s" % required)
    np.savez(dst, **out)
    print("wrote", dst)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
