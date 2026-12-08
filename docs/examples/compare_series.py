!pip install -q geo4bolivia
import geo4bolivia as geo

# the original and the reharmonized VIIRS-like light: do they rank the units alike?
res = geo.compare_series("ntl_viirs", "ntl_viirs_rh", "ntl_mean",
                         variable_b="ntl_mean_rh")
print(res.interpret())
res.fig
