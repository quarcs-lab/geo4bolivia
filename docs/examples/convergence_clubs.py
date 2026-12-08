!pip install -q geo4bolivia
import geo4bolivia as geo

lights = geo.load("ntl_viirs", variables="ln_ntl_mean", years=range(2017, 2025))
res = geo.convergence_clubs(lights, "ln_ntl_mean")    # 2017-2024, one era
print(res.interpret())
res.fig_map
