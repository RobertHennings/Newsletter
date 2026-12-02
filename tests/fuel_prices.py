import requests
import pandas as pd

stadt = "kiel"
url = f"https://infranode.dev/api/v1/cities/{stadt}/fuel-prices"

response = requests.get(url)
response.raise_for_status()
daten = response.json()

print(f"Durchschnittspreise in {stadt.capitalize()}:")
print(daten)

for station in daten.get("stations", []):
    if station.get("is_open"):
        print(
            f"{station['name']} ({station['brand']}): Diesel {station['diesel']} €"
            f" | E10 {station['e10']} €"
        )
data_block = daten["data"]
payload = data_block["payload"]
stations = payload["stations"]

# Convert stations list into a DataFrame
df = pd.DataFrame(stations)

# Optional: Add metadata columns from the parent objects
df["city"] = data_block["city_slug"]
df["retrieved_at"] = pd.to_datetime(data_block["retrieved_at"])
print(df.columns.tolist())  # Print column names to verify
# Preview the DataFrame
print(df[["name", "brand", "e5", "e10", "diesel", "is_open", "street", "house_number"]])
