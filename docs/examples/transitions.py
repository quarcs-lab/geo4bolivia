!pip install -q "geo4bolivia[dynamics]"
import geo4bolivia as geo

res = geo.transitions("ntl_viirs", "ln_ntl_mean", k=5, first=2017)   # the VIIRS era
print(res.interpret())
res.fig
