!pip install -q geo4bolivia==0.9.3
import numpy as np
import geo4bolivia as geo

ref = "v0.9.1"
ids = geo.load("sdg", variables=["index_sdg", "population"], ref=ref)
ids["log_population"] = np.log(ids["population"])
options = dict(first=2012, last=2024, ref=ref)
ols = geo.beta_convergence(ids, "index_sdg", controls=["log_population"], **options)
common = ids.loc[ids["geo_id"].isin(ols.df["geo_id"])]
w = geo.weights(common, ref=ref)
sdm = geo.beta_convergence(common, "index_sdg", controls=["log_population"],
                           spatial=True, weights=w, **options)
print(sdm.interpret())
sdm.impacts[["term", "direct", "p_direct", "indirect", "p_indirect"]]
