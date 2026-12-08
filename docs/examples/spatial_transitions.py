!pip install -q "geo4bolivia[dynamics]"
import geo4bolivia as geo

res = geo.spatial_transitions("ntl_viirs", "ntl_mean", k=5, first=2017)   # VIIRS era
print(res.interpret())
res.fig
