!pip install -q geo4bolivia
import geo4bolivia as geo
import plotly.express as px

print(geo.breaks("ntl_viirs")[["kind", "between", "periods", "adjusted"]])
df = geo.load("ntl_viirs", scale="country", variables="ntl_mean")
fig = px.line(df, x="year", y="ntl_mean", labels=geo.labels(df),
              title="Night-time light in Bolivia: two eras and a step")
for b in geo.breaks("ntl_viirs").query("kind != 'partial'")["between"]:
    fig.add_vline(x=int(b.split(" | ")[1]) - 0.5, line_dash="dot")
fig
