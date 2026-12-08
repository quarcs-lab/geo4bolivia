!pip install -q "geo4bolivia[panel]"
import numpy as np
import geo4bolivia as geo

pop = geo.overlay(geo.load("pop", years=range(2017, 2021)), "map343",
                  extensive=["pop"], source="map339")     # from the 2015 map to map343
panel = geo.combine({"ntl_viirs": "ln_ntl_mean"}, scale="map343",
                    years=range(2017, 2021), extra=[pop])
panel["ln_pop"] = np.log(panel["pop"])
res = geo.panel_model(panel, "ln_ntl_mean", "ln_pop")
print(res.interpret())
res.gt
