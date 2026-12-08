!pip install -q geo4bolivia
import warnings
import geo4bolivia as geo

df = geo.load("ntl_viirs", variables="ln_ntl_mean")
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always", geo.BreakWarning)
    geo.change(df, "ln_ntl_mean", first=2005, last=2024)    # across the 2011|2012 seam
print(caught[0].message)

with warnings.catch_warnings():
    warnings.simplefilter("error", geo.BreakWarning)        # stop at any break instead
    try:
        geo.change(df, "ln_ntl_mean", first=2005, last=2024)
    except geo.BreakWarning as w:
        print("stopped:", type(w).__name__)
