!pip install -q geo4bolivia
import geo4bolivia as geo

# each month of 2020-2021 against the same month in 2017-2019
res = geo.anomalies("ntl_viirs_m", "ntl_mean", baseline=(2017, 2019),
                    first="2020-01", last="2021-12")
print(res.interpret())
res.fig
