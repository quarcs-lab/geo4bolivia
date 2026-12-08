!pip install -q geo4bolivia
import geo4bolivia as geo

# the yearly cycle of night-time light within the VIIRS era, one line per department
res = geo.seasonality("ntl_viirs_m", "ntl_mean", by="department", first=2013)
print(res.interpret())
res.fig
