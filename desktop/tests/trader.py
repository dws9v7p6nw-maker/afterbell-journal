"""The trader the tests are about: in Sydney, with these accounts, symbols and tags. Imported before any app window or
database is made, so a journal in the tests starts with them."""
import config
import home_zone

home_zone.use("Australia/Sydney")
config.DEFAULT_ACCOUNTS[:] = [("25K", 25_000), ("50K", 50_000)]
config.DEFAULT_SYMBOLS[:] = ["Micro Gold (COMEX)", "Micro E-mini NASDAQ (MNQ)", "BTC", "Solana"]
config.DEFAULT_TAGS["Methodology"] = {
    "Fair Value Gap": ["Fair Value Gap good", "Fair Value Gap bad"],
    "Bias": ["Traded with higher-timeframe bias"],
    "Change of character": ["Change-of-character wick", "Change-of-character close"],
    "Entry": ["Waited for retracement"],
    "Rules": ["Rules broken"],
}
