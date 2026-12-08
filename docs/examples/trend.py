!pip install -q geo4bolivia
import geo4bolivia as geo

res = geo.trend("ntl_viirs", "ln_ntl_mean", by="department", first=2013)
print(res.interpret())
res.fig
