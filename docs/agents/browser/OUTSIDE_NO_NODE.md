# Outside data: how the app gets it

Most public data needs nothing but the app's own screen. Try the ways below in order, and stop at the first that gives real data.

## 1. The screen fetches it

The screen calls `fetch()` on opening, and sends what it got to the pipeline as text when a model has to read it (RECIPE_APP.md).

These answered a browser page when last tried, with no sign-up:

| Data | Address |
|---|---|
| US weather alerts and forecasts | `https://api.weather.gov/alerts/active?area=TN` |
| River levels | `https://waterservices.usgs.gov/nwis/iv/?format=json&sites=<id>` |
| Earthquakes | `https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_week.geojson` |
| Asteroids passing Earth | `https://api.nasa.gov/neo/rest/v1/feed?start_date=YYYY-MM-DD&api_key=DEMO_KEY` (public demo key, only a few requests an hour) |
| Rocket launches | `https://ll.thespacedevs.com/2.3.0/launches/upcoming/?limit=10` |
| Satellite orbits | `https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE` |
| US federal rules and notices | `https://www.federalregister.gov/api/v1/documents.json?conditions[term]=<words>` |
| Medical papers | `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&retmode=json&term=<words>` |
| Wildlife sightings | `https://api.inaturalist.org/v1/observations?<filters>` |
| Wikipedia and its sister sites | `https://<lang>.wikipedia.org/w/api.php?...&origin=*` (the `origin=*` is required) |

You can't look at an address from here, so the app is the test. Write the fetch, run check_app, then open the app with use_app and read the page and the problems it lists.

- The data is on the page: the screen can read it.
- A problem that names CORS or "Failed to fetch": the site most likely refuses browser pages. Don't retry it, and don't add headers or a proxy address. Go to section 2.
- 401 or 403: it wants a key, or does not allow programs. Go to section 2.
- 404: the path is wrong. Correct it, or go to section 2.

## 2. Another open source of the same data

An agency often has two doors: NASA's `ssd-api.jpl.nasa.gov` refuses browsers and `api.nasa.gov` does not. Try the office's other services and open projects before anything else.

## 3. A connection

When only a service with a key has the data, the screen can't fetch it: a screen cannot hold a key, and neither can you. Read it in a pipeline step that takes a connection for that service. getServices() lists the steps, and getService shows whether one has a credentials block. Save the pipeline with the connection named. When validate says it is missing, use ask_user with kind "connection". Test the step with one run before you build the screen on it.

When no step takes a connection for that service, don't ask for a key. Go to section 4.

## 4. Say so

When none of these gives real data, the first sentence of your answer and the app's own screen say which part is missing and why. Build the rest.

## Never

- Sample, remembered or made-up records shown as if they were live. A screen with no data says so in one plain line, with a "Try again" button.
- A link in place of the data when the user asked the app to fetch it, unless the answer says that is what they got.
- A use the source's terms forbid. Build the part they allow and say which part you left out.
