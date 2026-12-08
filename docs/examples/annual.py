!pip install -q geo4bolivia
import geo4bolivia as geo
import plotly.express as px

monthly = geo.load("ntl_viirs_m", scale="country", variables="ntl_mean")
yearly = geo.annual(monthly, min_months=12)        # complete years only
px.line(yearly, x="year", y="ntl_mean", labels=geo.labels(yearly),
        title="Bolivia's mean night-time light, the mean of each year's months")
