"""
universe_manager.py — Fast Curated Index, Deduplication & Display Metadata Manager
===================================================================================
Manages the four scanner universes strictly from the curated local NSE index files:
  1. Nifty 500        (nifty500.txt — Priority 1, preserved completely untouched)
  2. Midcap 150       (niftymidcap.txt — Priority 2, excludes Nifty 500)
  3. Smallcap 250     (niftysmallcap.txt — Priority 3, excludes Nifty 500 & Midcap 150)
  4. MidSmallcap 400  (niftymidsmall400.txt — Non-Nifty 500 union of Midcap 150 + Smallcap 250)

Notes:
  - Uses ONLY local constituent lists (zero 2,200-stock NSE EQUITY_L.csv download).
  - Applies NO extra Market Cap or minimum share-volume rejection filters in Midcap/Smallcap/400;
    all existing scanner liquidity & strategy rules run unchanged.
  - Background Yahoo Finance v7 quote lookup populates display Market Cap (INR Cr) for UI columns
    for tracked tickers only, without ever blocking scanner startup or readiness.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import gc
import gzip
import json
import os
import random
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

DATA_DIR = os.path.dirname(os.path.abspath(__file__))
PERSISTENT_DIR = "/data" if os.path.isdir("/data") else DATA_DIR
META_CACHE_GZ_FILE = os.path.join(PERSISTENT_DIR, "universe_meta_cache.json.gz")
META_FALLBACK_GZ_FILE = os.path.join(DATA_DIR, "universe_meta_cache.json.gz")

META_REFRESH_TTL_SEC = 12 * 3600.0
META_RETRY_COOLDOWN_SEC = 300.0

# Canonical NSE ticker renames / Yahoo Finance ticker aliases
SYMBOL_MAP: Dict[str, str] = {
    "TATAMOTORS": "TMPV",
    "ZOMATO": "ETERNAL",
    "MCDOWELL-N": "UNITDSPR",
    "LTI": "LTIM",
    "CADILAHC": "ZYDUSLIFE",
    "MINDTREE": "LTIM",
    "TATAMTRDVR": "TMCV",
    "KALPATPOWR": "KPIL",
    "GMRINFRA": "GMRAIRPORT",
    "MAHINDCIE": "CIEINDIA",
    "TBOEK": "TBOTEK",
    "NIPPON": "NAM-INDIA",
    "ARCHIAN": "ACI",
    "VENKYS": "VENKEYS",
    "AEGISCHEM": "AEGISLOG",
    "CAPL": "CAPLIPOI",
    "SUVENPHAR": "COHANCE",
    "CENTURYTEX": "ABREL",
    "HBLPOWER": "HBLENGINE",
    "SWANENERGY": "SWANCORP",
    "PEL": "PIRAMALFIN",
    "EIHHOTEL": "EIHOTEL",
}

# Official company names from NSE Midcap 150 + Smallcap 250 / MidSmallcap 400 CSVs
_INDEX_CSV_COMPANIES: Dict[str, str] = {
    "360ONE": "360 ONE WAM Ltd.",
    "ACC": "ACC Ltd.",
    "ACMESOLAR": "ACME Solar Holdings Ltd.",
    "AIAENG": "AIA Engineering Ltd.",
    "APLAPOLLO": "APL Apollo Tubes Ltd.",
    "AUBANK": "AU Small Finance Bank Ltd.",
    "AWL": "AWL Agri Business Ltd.",
    "AADHARHFC": "Aadhar Housing Finance Ltd.",
    "AARTIIND": "Aarti Industries Ltd.",
    "AAVAS": "Aavas Financiers Ltd.",
    "ABBOTINDIA": "Abbott India Ltd.",
    "ACE": "Action Construction Equipment Ltd.",
    "ACUTAAS": "Acutaas Chemicals Ltd.",
    "ATGL": "Adani Total Gas Ltd.",
    "ABCAPITAL": "Aditya Birla Capital Ltd.",
    "ABREL": "Aditya Birla Real Estate Ltd.",
    "ABSLAMC": "Aditya Birla Sun Life AMC Ltd.",
    "CPPLUS": "Aditya Infotech Ltd.",
    "AEGISLOG": "Aegis Logistics Ltd.",
    "AEGISVOPAK": "Aegis Vopak Terminals Ltd.",
    "AETHER": "Aether Industries Ltd.",
    "AFCONS": "Afcons Infrastructure Ltd.",
    "AFFLE": "Affle 3i Ltd.",
    "AJANTPHARM": "Ajanta Pharmaceuticals Ltd.",
    "ALKEM": "Alkem Laboratories Ltd.",
    "ABDL": "Allied Blenders and Distillers Ltd.",
    "ARE&M": "Amara Raja Energy & Mobility Ltd.",
    "AMBER": "Amber Enterprises India Ltd.",
    "ANANDRATHI": "Anand Rathi Wealth Ltd.",
    "ANANTRAJ": "Anant Raj Ltd.",
    "ANGELONE": "Angel One Ltd.",
    "ANTHEM": "Anthem Biosciences Ltd.",
    "ANURAS": "Anupam Rasayan India Ltd.",
    "APARINDS": "Apar Industries Ltd.",
    "APOLLOTYRE": "Apollo Tyres Ltd.",
    "APTUS": "Aptus Value Housing Finance India Ltd.",
    "ASAHIINDIA": "Asahi India Glass Ltd.",
    "ASHOKLEY": "Ashok Leyland Ltd.",
    "ASTERDM": "Aster DM Quality Care Ltd.",
    "ASTRAL": "Astral Ltd.",
    "ATHERENERG": "Ather Energy Ltd.",
    "ATUL": "Atul Ltd.",
    "AUROPHARMA": "Aurobindo Pharma Ltd.",
    "AIIL": "Authum Investment & Infrastructure Ltd.",
    "AVANTIFEED": "Avanti Feeds Ltd.",
    "AZAD": "Azad Engineering Ltd.",
    "BEML": "BEML Ltd.",
    "BLS": "BLS International Services Ltd.",
    "BAGMANE": "Bagmane Prime Office REIT",
    "BAJAJHFL": "Bajaj Housing Finance Ltd.",
    "BALKRISIND": "Balkrishna Industries Ltd.",
    "BALRAMCHIN": "Balrampur Chini Mills Ltd.",
    "BANDHANBNK": "Bandhan Bank Ltd.",
    "BANKINDIA": "Bank of India",
    "MAHABANK": "Bank of Maharashtra",
    "BATAINDIA": "Bata India Ltd.",
    "BELRISE": "Belrise Industries Ltd.",
    "BERGEPAINT": "Berger Paints India Ltd.",
    "BHARATCOAL": "Bharat Coking Coal Ltd.",
    "BDL": "Bharat Dynamics Ltd.",
    "BHARATFORG": "Bharat Forge Ltd.",
    "BHEL": "Bharat Heavy Electricals Ltd.",
    "BHARTIHEXA": "Bharti Hexacom Ltd.",
    "GROWW": "Billionbrains Garage Ventures Ltd.",
    "BIOCON": "Biocon Ltd.",
    "BSOFT": "Birlasoft Ltd.",
    "BBOX": "Black Box Ltd.",
    "BLUESTARCO": "Blue Star Ltd.",
    "FIRSTCRY": "Brainbees Solutions Ltd.",
    "BRIGADE": "Brigade Enterprises Ltd.",
    "BIRET": "Brookfield India Real Estate Trust",
    "CCL": "CCL Products (I) Ltd.",
    "CESC": "CESC Ltd.",
    "CIEINDIA": "CIE Automotive India Ltd.",
    "CRISIL": "CRISIL Ltd.",
    "CANFINHOME": "Can Fin Homes Ltd.",
    "CANHLIFE": "Canara HSBC Life Insurance Company Ltd.",
    "CAPLIPOINT": "Caplin Point Laboratories Ltd.",
    "CGCL": "Capri Global Capital Ltd.",
    "CARBORUNIV": "Carborundum Universal Ltd.",
    "CARTRADE": "Cartrade Tech Ltd.",
    "CASTROLIND": "Castrol India Ltd.",
    "CEATLTD": "Ceat Ltd.",
    "CEMPRO": "Cemindia Projects Ltd.",
    "CENTRALBK": "Central Bank of India",
    "CDSL": "Central Depository Services (India) Ltd.",
    "CMPDI": "Central Mine Planning & Design Institute Ltd.",
    "CHAMBLFERT": "Chambal Fertilizers & Chemicals Ltd.",
    "CHENNPETRO": "Chennai Petroleum Corporation Ltd.",
    "CHOICEIN": "Choice International Ltd.",
    "CHOLAHLDNG": "Cholamandalam Financial Holdings Ltd.",
    "CUB": "City Union Bank Ltd.",
    "CLEANMAX": "Clean Max Enviro Energy Solutions Ltd.",
    "CLEAN": "Clean Science and Technology Ltd.",
    "COCHINSHIP": "Cochin Shipyard Ltd.",
    "COFORGE": "Coforge Ltd.",
    "COHANCE": "Cohance Lifesciences Ltd.",
    "COLPAL": "Colgate Palmolive (India) Ltd.",
    "CAMS": "Computer Age Management Services Ltd.",
    "CONCORDBIO": "Concord Biotech Ltd.",
    "CONCOR": "Container Corporation of India Ltd.",
    "COROMANDEL": "Coromandel International Ltd.",
    "CRAFTSMAN": "Craftsman Automation Ltd.",
    "CREDITACC": "CreditAccess Grameen Ltd.",
    "CROMPTON": "Crompton Greaves Consumer Electricals Ltd.",
    "CUPID": "Cupid Ltd.",
    "CYIENT": "Cyient Ltd.",
    "DOMS": "DOMS Industries Ltd.",
    "DABUR": "Dabur India Ltd.",
    "DALBHARAT": "Dalmia Bharat Ltd.",
    "DATAPATTNS": "Data Patterns (India) Ltd.",
    "DEEPAKFERT": "Deepak Fertilisers & Petrochemicals Corp. Ltd.",
    "DEEPAKNTR": "Deepak Nitrite Ltd.",
    "DELHIVERY": "Delhivery Ltd.",
    "DEVYANI": "Devyani International Ltd.",
    "DIXON": "Dixon Technologies (India) Ltd.",
    "LALPATHLAB": "Dr. Lal Path Labs Ltd.",
    "EIDPARRY": "E.I.D. Parry (India) Ltd.",
    "EIHOTEL": "EIH Ltd.",
    "EMBASSY": "EMBASSY OFFICE PARKS REIT",
    "ELECON": "Elecon Engineering Co. Ltd.",
    "ELGIEQUIP": "Elgi Equipments Ltd.",
    "EMAMILTD": "Emami Ltd.",
    "EMCURE": "Emcure Pharmaceuticals Ltd.",
    "EMMVEE": "Emmvee Photovoltaic Power Ltd.",
    "ENDURANCE": "Endurance Technologies Ltd.",
    "ENGINERSIN": "Engineers India Ltd.",
    "ESCORTS": "Escorts Kubota Ltd.",
    "EXIDEIND": "Exide Industries Ltd.",
    "NYKAA": "FSN E-Commerce Ventures Ltd.",
    "FEDERALBNK": "Federal Bank Ltd.",
    "FACT": "Fertilisers and Chemicals Travancore Ltd.",
    "FINCABLES": "Finolex Cables Ltd.",
    "FSL": "Firstsource Solutions Ltd.",
    "FIVESTAR": "Five-Star Business Finance Ltd.",
    "FORCEMOT": "Force Motors Ltd.",
    "FORTIS": "Fortis Healthcare Ltd.",
    "FRACTAL": "Fractal Analytics Ltd.",
    "GVT&D": "GE Vernova T&D India Ltd.",
    "GMRAIRPORT": "GMR Airports Ltd.",
    "GABRIEL": "Gabriel India Ltd.",
    "GALLANTT": "Gallantt Ispat Ltd.",
    "GRSE": "Garden Reach Shipbuilders & Engineers Ltd.",
    "GICRE": "General Insurance Corporation of India",
    "GILLETTE": "Gillette India Ltd.",
    "GLAND": "Gland Pharma Ltd.",
    "GLAXO": "Glaxosmithkline Pharmaceuticals Ltd.",
    "GLENMARK": "Glenmark Pharmaceuticals Ltd.",
    "MEDANTA": "Global Health Ltd.",
    "GPIL": "Godawari Power & Ispat Ltd.",
    "GODFRYPHLP": "Godfrey Phillips India Ltd.",
    "GODREJIND": "Godrej Industries Ltd.",
    "GODREJPROP": "Godrej Properties Ltd.",
    "GRANULES": "Granules India Ltd.",
    "GRAPHITE": "Graphite India Ltd.",
    "GRAVITA": "Gravita India Ltd.",
    "GESHIP": "Great Eastern Shipping Co. Ltd.",
    "FLUOROCHEM": "Gujarat Fluorochemicals Ltd.",
    "GMDCLTD": "Gujarat Mineral Development Corporation Ltd.",
    "HBLENGINE": "HBL Engineering Ltd.",
    "HDBFS": "HDB Financial Services Ltd.",
    "HEGAM": "HEG Advanced Materials Ltd.",
    "HFCL": "HFCL Ltd.",
    "HAVELLS": "Havells India Ltd.",
    "HEROMOTOCO": "Hero MotoCorp Ltd.",
    "HEXT": "Hexaware Technologies Ltd.",
    "HSCL": "Himadri Speciality Chemical Ltd.",
    "HINDCOPPER": "Hindustan Copper Ltd.",
    "HINDPETRO": "Hindustan Petroleum Corporation Ltd.",
    "HOMEFIRST": "Home First Finance Company India Ltd.",
    "HONASA": "Honasa Consumer Ltd.",
    "HONAUT": "Honeywell Automation India Ltd.",
    "HUDCO": "Housing & Urban Development Corporation Ltd.",
    "ICICILIFE": "ICICI Life Insurance Ltd.",
    "ICICIGI": "ICICI Lombard General Insurance Company Ltd.",
    "ICICIAMC": "ICICI Prudential Asset Management Company Ltd.",
    "IDBI": "IDBI Bank Ltd.",
    "IDFCFIRSTB": "IDFC First Bank Ltd.",
    "IFCI": "IFCI Ltd.",
    "IIFL": "IIFL Finance Ltd.",
    "INOXINDIA": "INOX India Ltd.",
    "IRB": "IRB Infrastructure Developers Ltd.",
    "IRCON": "IRCON International Ltd.",
    "ITCHOTELS": "ITC Hotels Ltd.",
    "ITI": "ITI Ltd.",
    "INDIACEM": "India Cements Ltd.",
    "INDIAMART": "Indiamart Intermesh Ltd.",
    "INDIANB": "Indian Bank",
    "IEX": "Indian Energy Exchange Ltd.",
    "INDHOTEL": "Indian Hotels Co. Ltd.",
    "IOB": "Indian Overseas Bank",
    "IRCTC": "Indian Railway Catering And Tourism Corporation Ltd.",
    "IREDA": "Indian Renewable Energy Development Agency Ltd.",
    "IGL": "Indraprastha Gas Ltd.",
    "INDUSTOWER": "Indus Towers Ltd.",
    "INDUSINDBK": "IndusInd Bank Ltd.",
    "NAUKRI": "Info Edge (India) Ltd.",
    "INOXWIND": "Inox Wind Ltd.",
    "INTELLECT": "Intellect Design Arena Ltd.",
    "IGIL": "International Gemological Institute Ltd.",
    "IKS": "Inventurus Knowledge Solutions Ltd.",
    "IPCALAB": "Ipca Laboratories Ltd.",
    "JKCEMENT": "J.K. Cement Ltd.",
    "JBMA": "JBM Auto Ltd.",
    "JKTYRE": "JK Tyre & Industries Ltd.",
    "JMFINANCIL": "JM Financial Ltd.",
    "JSWCEMENT": "JSW Cement Ltd.",
    "JSWENERGY": "JSW Energy Ltd.",
    "JSWINFRA": "JSW Infrastructure Ltd.",
    "JAINREC": "Jain Resource Recycling Ltd.",
    "JPPOWER": "Jaiprakash Power Ventures Ltd.",
    "J&KBANK": "Jammu & Kashmir Bank Ltd.",
    "JINDALSAW": "Jindal Saw Ltd.",
    "JSL": "Jindal Stainless Ltd.",
    "JUBLFOOD": "Jubilant Foodworks Ltd.",
    "JUBLINGREA": "Jubilant Ingrevia Ltd.",
    "JWL": "Jupiter Wagons Ltd.",
    "JYOTICNC": "Jyoti CNC Automation Ltd.",
    "KPRMILL": "K.P.R. Mill Ltd.",
    "KEI": "KEI Industries Ltd.",
    "KPITTECH": "KPIT Technologies Ltd.",
    "KSB": "KSB Ltd.",
    "KAJARIACER": "Kajaria Ceramics Ltd.",
    "KPIL": "Kalpataru Projects International Ltd.",
    "KALYANKJIL": "Kalyan Jewellers India Ltd.",
    "KARURVYSYA": "Karur Vysya Bank Ltd.",
    "KAYNES": "Kaynes Technology India Ltd.",
    "KEC": "Kec International Ltd.",
    "KFINTECH": "Kfin Technologies Ltd.",
    "KIRLOSBROS": "Kirloskar Brothers Ltd.",
    "KIRLOSENG": "Kirloskar Oil Eng Ltd.",
    "KIMS": "Krishna Institute of Medical Sciences Ltd.",
    "LTF": "L&T Finance Ltd.",
    "LTTS": "L&T Technology Services Ltd.",
    "LGEINDIA": "LG Electronics India Ltd.",
    "LICHSGFIN": "LIC Housing Finance Ltd.",
    "LTFOODS": "LT Foods Ltd.",
    "LAURUSLABS": "Laurus Labs Ltd.",
    "LEMONTREE": "Lemon Tree Hotels Ltd.",
    "LENSKART": "Lenskart Solutions Ltd.",
    "LICI": "Life Insurance Corporation of India",
    "LINDEINDIA": "Linde India Ltd.",
    "LLOYDSME": "Lloyds Metals And Energy Ltd.",
    "LODHA": "Lodha Developers Ltd.",
    "LUPIN": "Lupin Ltd.",
    "MMTC": "MMTC Ltd.",
    "MRF": "MRF Ltd.",
    "MTARTECH": "MTAR Technologies Ltd.",
    "MGL": "Mahanagar Gas Ltd.",
    "M&MFIN": "Mahindra & Mahindra Financial Services Ltd.",
    "MANAPPURAM": "Manappuram Finance Ltd.",
    "MRPL": "Mangalore Refinery & Petrochemicals Ltd.",
    "MANKIND": "Mankind Pharma Ltd.",
    "MARICO": "Marico Ltd.",
    "MFSL": "Max Financial Services Ltd.",
    "MEESHO": "Meesho Ltd.",
    "MINDACORP": "Minda Corporation Ltd.",
    "MSUMI": "Motherson Sumi Wiring India Ltd.",
    "MOTILALOFS": "Motilal Oswal Financial Services Ltd.",
    "MPHASIS": "MphasiS Ltd.",
    "MCX": "Multi Commodity Exchange of India Ltd.",
    "NATCOPHARM": "NATCO Pharma Ltd.",
    "NBCC": "NBCC (India) Ltd.",
    "NCC": "NCC Ltd.",
    "NHPC": "NHPC Ltd.",
    "NLCINDIA": "NLC India Ltd.",
    "NMDC": "NMDC Ltd.",
    "NSLNISP": "NMDC Steel Ltd.",
    "NTPCGREEN": "NTPC Green Energy Ltd.",
    "NH": "Narayana Hrudayalaya Ltd.",
    "NATIONALUM": "National Aluminium Co. Ltd.",
    "NAVA": "Nava Ltd.",
    "NAVINFLUOR": "Navin Fluorine International Ltd.",
    "NETWEB": "Netweb Technologies India Ltd.",
    "NEULANDLAB": "Neuland Laboratories Ltd.",
    "NAM-INDIA": "Nippon Life India Asset Management Ltd.",
    "NUVAMA": "Nuvama Wealth Management Ltd.",
    "NUVOCO": "Nuvoco Vistas Corporation Ltd.",
    "OBEROIRLTY": "Oberoi Realty Ltd.",
    "OIL": "Oil India Ltd.",
    "OLAELEC": "Ola Electric Mobility Ltd.",
    "OLECTRA": "Olectra Greentech Ltd.",
    "PAYTM": "One 97 Communications Ltd.",
    "ONESOURCE": "Onesource Specialty Pharma Ltd.",
    "OFSS": "Oracle Financial Services Software Ltd.",
    "POLICYBZR": "PB Fintech Ltd.",
    "PCBL": "PCBL Chemical Ltd.",
    "PGEL": "PG Electroplast Ltd.",
    "PIIND": "PI Industries Ltd.",
    "PNBHOUSING": "PNB Housing Finance Ltd.",
    "PTCIL": "PTC Industries Ltd.",
    "PVRINOX": "PVR INOX Ltd.",
    "PAGEIND": "Page Industries Ltd.",
    "PARADEEP": "Paradeep Phosphates Ltd.",
    "PATANJALI": "Patanjali Foods Ltd.",
    "PERSISTENT": "Persistent Systems Ltd.",
    "PETRONET": "Petronet LNG Ltd.",
    "PHOENIXLTD": "Phoenix Mills Ltd.",
    "PWL": "Physicswallah Ltd.",
    "PINELABS": "Pine Labs Ltd.",
    "PIRAMALFIN": "Piramal Finance Ltd.",
    "PPLPHARMA": "Piramal Pharma Ltd.",
    "POLYMED": "Poly Medicure Ltd.",
    "POONAWALLA": "Poonawalla Fincorp Ltd.",
    "PREMIERENE": "Premier Energies Ltd.",
    "PRESTIGE": "Prestige Estates Projects Ltd.",
    "PFOCUS": "Prime Focus Ltd.",
    "PRIVISCL": "Privi Speciality Chemicals Ltd.",
    "RRKABEL": "R R Kabel Ltd.",
    "RBLBANK": "RBL Bank Ltd.",
    "RECLTD": "REC Ltd.",
    "RHIM": "RHI MAGNESITA INDIA LTD.",
    "RITES": "RITES Ltd.",
    "RADICO": "Radico Khaitan Ltd",
    "RVNL": "Rail Vikas Nigam Ltd.",
    "RAILTEL": "Railtel Corporation Of India Ltd.",
    "RAINBOW": "Rainbow Childrens Medicare Ltd.",
    "RKFORGE": "Ramkrishna Forgings Ltd.",
    "REDINGTON": "Redington Ltd.",
    "RPOWER": "Reliance Power Ltd.",
    "RUBICON": "Rubicon Research Ltd.",
    "SBICARD": "SBI Cards and Payment Services Ltd.",
    "SJVN": "SJVN Ltd.",
    "SHRIPISTON": "SPR Auto Technologies Ltd.",
    "SRF": "SRF Ltd.",
    "SAGILITY": "Sagility Ltd.",
    "SAILIFE": "Sai Life Sciences Ltd.",
    "SAMMAANCAP": "Sammaan Capital Ltd.",
    "SANSERA": "Sansera Engineering Ltd.",
    "SARDAEN": "Sarda Energy and Minerals Ltd.",
    "SCHAEFFLER": "Schaeffler India Ltd.",
    "SCHNEIDER": "Schneider Electric Infrastructure Ltd.",
    "SCI": "Shipping Corporation of India Ltd.",
    "SHREECEM": "Shree Cement Ltd.",
    "SHYAMMETL": "Shyam Metalics and Energy Ltd.",
    "SIGNATURE": "Signatureglobal (India) Ltd.",
    "SOBHA": "Sobha Ltd.",
    "SONACOMS": "Sona BLW Precision Forgings Ltd.",
    "STARHEALTH": "Star Health and Allied Insurance Company Ltd.",
    "SAIL": "Steel Authority of India Ltd.",
    "STLTECH": "Sterlite Technologies Ltd.",
    "SUMICHEM": "Sumitomo Chemical India Ltd.",
    "SUNTV": "Sun TV Network Ltd.",
    "SUNDARMFIN": "Sundaram Finance Ltd.",
    "SUPREMEIND": "Supreme Industries Ltd.",
    "SUZLON": "Suzlon Energy Ltd.",
    "SWANCORP": "Swan Corp Ltd.",
    "SWIGGY": "Swiggy Ltd.",
    "SYNGENE": "Syngene International Ltd.",
    "SYRMA": "Syrma SGS Technology Ltd.",
    "TBOTEK": "TBO Tek Ltd.",
    "TDPOWERSYS": "TD Power Systems Ltd.",
    "TATACHEM": "Tata Chemicals Ltd.",
    "TATACOMM": "Tata Communications Ltd.",
    "TATAELXSI": "Tata Elxsi Ltd.",
    "TATAINVEST": "Tata Investment Corporation Ltd.",
    "TATATECH": "Tata Technologies Ltd.",
    "TTML": "Tata Teleservices (Maharashtra) Ltd.",
    "TECHNOE": "Techno Electric & Engineering Company Ltd.",
    "TEGA": "Tega Industries Ltd.",
    "TEJASNET": "Tejas Networks Ltd.",
    "TENNIND": "Tenneco Clean Air India Ltd.",
    "THANGAMAYL": "Thangamayil Jewellery Ltd.",
    "NIACL": "The New India Assurance Company Ltd.",
    "RAMCOCEM": "The Ramco Cements Ltd.",
    "THERMAX": "Thermax Ltd.",
    "TIMKEN": "Timken India Ltd.",
    "TITAGARH": "Titagarh Rail Systems Ltd.",
    "TORNTPOWER": "Torrent Power Ltd.",
    "TARIL": "Transformers And Rectifiers (India) Ltd.",
    "TRIDENT": "Trident Ltd.",
    "TRITURBINE": "Triveni Turbine Ltd.",
    "TIINDIA": "Tube Investments of India Ltd.",
    "UCOBANK": "UCO Bank",
    "UNOMINDA": "UNO Minda Ltd.",
    "UPL": "UPL Ltd.",
    "UTIAMC": "UTI Asset Management Company Ltd.",
    "UBL": "United Breweries Ltd.",
    "UNITDSPR": "United Spirits Ltd.",
    "URBANCO": "Urban Company Ltd.",
    "USHAMART": "Usha Martin Ltd.",
    "VTL": "Vardhman Textiles Ltd.",
    "VISL": "Vedanta Iron and Steel Ltd.",
    "VOGL": "Vedanta Oil and Gas Ltd.",
    "VEDPOWER": "Vedanta Power Ltd.",
    "VIJAYA": "Vijaya Diagnostic Centre Ltd.",
    "VMM": "Vishal Mega Mart Ltd.",
    "VOLTAS": "Voltas Ltd.",
    "WAAREEENER": "Waaree Energies Ltd.",
    "WELCORP": "Welspun Corp Ltd.",
    "WELSPUNLIV": "Welspun Living Ltd.",
    "WHIRLPOOL": "Whirlpool of India Ltd.",
    "WOCKPHARMA": "Wockhardt Ltd.",
    "YESBANK": "Yes Bank Ltd.",
    "ZFCVINDIA": "ZF Commercial Vehicle Control Systems India Ltd.",
    "ZEEL": "Zee Entertainment Enterprises Ltd.",
    "ZENTEC": "Zen Technologies Ltd.",
    "ZENSARTECH": "Zensar Technolgies Ltd.",
    "ZYDUSWELL": "Zydus Wellness Ltd.",
    "ECLERX": "eClerx Services Ltd.",
}

BASE_COMPANY_NAMES: Dict[str, str] = {
    **_INDEX_CSV_COMPANIES,
    "RELIANCE": "Reliance Industries Ltd.",
    "TCS": "Tata Consultancy Services Ltd.",
    "HDFCBANK": "HDFC Bank Ltd.",
    "ICICIBANK": "ICICI Bank Ltd.",
    "BHARTIARTL": "Bharti Airtel Ltd.",
    "SBIN": "State Bank of India",
    "INFY": "Infosys Ltd.",
    "ITC": "ITC Ltd.",
    "HINDUNILVR": "Hindustan Unilever Ltd.",
    "LT": "Larsen & Toubro Ltd.",
    "BAJFINANCE": "Bajaj Finance Ltd.",
    "HCLTECH": "HCL Technologies Ltd.",
    "MARUTI": "Maruti Suzuki India Ltd.",
    "SUNPHARMA": "Sun Pharmaceutical Ind. Ltd.",
    "ADANIENT": "Adani Enterprises Ltd.",
    "TATAMOTORS": "Tata Motors Ltd.",
    "KOTAKBANK": "Kotak Mahindra Bank Ltd.",
    "TITAN": "Titan Company Ltd.",
    "ONGC": "Oil & Natural Gas Corp Ltd.",
    "NTPC": "NTPC Ltd.",
    "AXISBANK": "Axis Bank Ltd.",
    "ADANIGREEN": "Adani Green Energy Ltd.",
    "POWERGRID": "Power Grid Corporation of India",
    "COALINDIA": "Coal India Ltd.",
    "TATASTEEL": "Tata Steel Ltd.",
    "BAJAJFINSV": "Bajaj Finserv Ltd.",
    "M&M": "Mahindra & Mahindra Ltd.",
    "ADANIPORTS": "Adani Ports & SEZ Ltd.",
    "ASIANPAINT": "Asian Paints Ltd.",
    "WIPRO": "Wipro Ltd.",
    "ULTRACEMCO": "UltraTech Cement Ltd.",
    "IOC": "Indian Oil Corporation Ltd.",
    "NESTLEIND": "Nestle India Ltd.",
    "GRASIM": "Grasim Industries Ltd.",
    "JSWSTEEL": "JSW Steel Ltd.",
    "BEL": "Bharat Electronics Ltd.",
    "VEDL": "Vedanta Ltd.",
    "ZOMATO": "Zomato Ltd.",
    "VBL": "Varun Beverages Ltd.",
    "TRENT": "Trent Ltd.",
    "HAL": "Hindustan Aeronautics Ltd.",
    "DLF": "DLF Ltd.",
    "SIEMENS": "Siemens Ltd.",
    "PFC": "Power Finance Corporation Ltd.",
    "INDUSINDBK": "IndusInd Bank Ltd.",
    "TATACONSUM": "Tata Consumer Products Ltd.",
    "DRREDDY": "Dr. Reddy's Laboratories Ltd.",
    "DIVISLAB": "Divi's Laboratories Ltd.",
    "CIPLA": "Cipla Ltd.",
    "SBILIFE": "SBI Life Insurance Co Ltd.",
    "EICHERMOT": "Eicher Motors Ltd.",
    "BRITANNIA": "Britannia Industries Ltd.",
    "APOLLOHOSP": "Apollo Hospitals Enterprise Ltd.",
    "HINDALCO": "Hindalco Industries Ltd.",
    "PIDILITIND": "Pidilite Industries Ltd.",
    "HDFCLIFE": "HDFC Life Insurance Co Ltd.",
    "BAJAJ-AUTO": "Bajaj Auto Ltd.",
    "LTIM": "LTIMindtree Ltd.",
    "TECHM": "Tech Mahindra Ltd.",
    "CHOLAFIN": "Cholamandalam Inv & Fin Co",
    "TORNTPHARM": "Torrent Pharmaceuticals Ltd.",
    "MAXHEALTH": "Max Healthcare Institute Ltd.",
    "ASTRAZEN": "AstraZeneca Pharma India",
    "POWERINDIA": "Hitachi Energy India Ltd.",
    "ENRIN": "Siemens Energy India Ltd.",
}

_NIFTY50_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "BHARTIARTL", "SBIN", "INFY", "ITC",
    "HINDUNILVR", "LT", "BAJFINANCE", "HCLTECH", "MARUTI", "SUNPHARMA", "ADANIENT",
    "TATAMOTORS", "KOTAKBANK", "TITAN", "ONGC", "NTPC", "AXISBANK", "POWERGRID",
    "COALINDIA", "TATASTEEL", "BAJAJFINSV", "M&M", "ADANIPORTS", "ULTRACEMCO",
    "ASIANPAINT", "GRASIM", "JSWSTEEL", "TECHM", "HINDALCO", "CIPLA", "DRREDDY",
    "NESTLEIND", "TATACONSUM", "WIPRO", "INDUSINDBK", "APOLLOHOSP", "EICHERMOT",
    "SBILIFE", "HDFCLIFE", "BAJAJ-AUTO", "TRENT", "BEL", "SHRIRAMFIN", "JIOFIN",
    "ZOMATO", "INDIGO",
]

_NIFTY_NEXT50_SYMBOLS = [
    "HAL", "VEDL", "DLF", "SIEMENS", "IOC", "BPCL", "GAIL", "PFC", "RECLTD", "IRFC",
    "CHOLAFIN", "TVSMOTOR", "MOTHERSON", "HEROMOTOCO", "BRITANNIA", "DIVISLAB",
    "PNB", "CANBK", "BANKBARODA", "HAVELLS", "PIDILITIND", "GODREJCP", "DABUR",
    "MARICO", "AMBUJACEM", "JINDALSTEL", "TORNTPHARM", "SHREECEM", "VBL",
    "ADANIGREEN", "ADANIPOWER", "ADANIENSOL", "ABB", "BAJAJHLDNG", "BOSCHLTD",
    "CGPOWER", "DMART", "ICICIGI", "ICICIPRULI", "LTIM", "LICI", "LODHA", "NAUKRI",
    "NHPC", "OFSS", "POLYCAB", "TATAPOWER", "TORNTPOWER", "UNITDSPR", "ZYDUSLIFE",
]

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def load_symbol_file(filename: str) -> List[str]:
    """Loads unique uppercase stock symbols from a text file in DATA_DIR."""
    filepath = os.path.join(DATA_DIR, filename)
    if not os.path.exists(filepath):
        return []
    symbols: List[str] = []
    seen: Set[str] = set()
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip().upper()
            if line and not line.startswith("#") and line not in seen:
                seen.add(line)
                symbols.append(line)
    return symbols


def canonical_symbol(symbol: str) -> str:
    """Returns canonical NSE symbol identifier (resolving .NS/.BO suffixes & SYMBOL_MAP aliases)."""
    sym = (symbol or "").strip().upper()
    if sym.endswith(".NS") or sym.endswith(".BO"):
        sym = sym.rsplit(".", 1)[0]
    return SYMBOL_MAP.get(sym, sym)


def normalize_index_param(index_param: str) -> str:
    """Normalizes UI/API universe names to 'nifty500', 'midcap', 'smallcap', or 'midsmall400'."""
    val = (index_param or "nifty500").strip().lower()
    if val in (
        "midcap", "all_midcap", "all-midcap", "all mid-cap", "all mid-cap stocks",
        "midcap150", "midcap 150", "midcap_150", "nifty midcap 150",
    ):
        return "midcap"
    if val in (
        "smallcap", "all_smallcap", "all-smallcap", "all small-cap", "all small-cap stocks",
        "smallcap250", "smallcap 250", "smallcap_250", "nifty smallcap 250",
    ):
        return "smallcap"
    if val in (
        "midsmall400", "midsmallcap400", "mid_small_400", "midsmall 400", "mid-small 400",
        "nifty midsmallcap 400", "microcap400", "microcap", "microcap 400",
    ):
        return "midsmall400"
    if val in ("nifty50", "nifty100", "nifty500"):
        return val
    return "nifty500"


# Preserved Nifty 500 / 100 / 50 constituent lists (100% untouched)
UNIVERSE_NIFTY500: List[str] = load_symbol_file("nifty500.txt") or list(BASE_COMPANY_NAMES.keys())
_NIFTY500_RAW_SET: Set[str] = set(UNIVERSE_NIFTY500)
_NIFTY500_CANON_SET: Set[str] = {canonical_symbol(s) for s in UNIVERSE_NIFTY500} | _NIFTY500_RAW_SET

UNIVERSE_NIFTY50: List[str] = [s for s in _NIFTY50_SYMBOLS if s in _NIFTY500_RAW_SET] or UNIVERSE_NIFTY500[:50]
UNIVERSE_NIFTY100: List[str] = UNIVERSE_NIFTY50 + [
    s for s in _NIFTY_NEXT50_SYMBOLS if s in _NIFTY500_RAW_SET and s not in UNIVERSE_NIFTY50
]
if len(UNIVERSE_NIFTY100) < 100:
    _n100_set = set(UNIVERSE_NIFTY100)
    for _s in UNIVERSE_NIFTY500:
        if _s not in _n100_set:
            UNIVERSE_NIFTY100.append(_s)
            _n100_set.add(_s)
        if len(UNIVERSE_NIFTY100) >= 100:
            break

# Exact user-specified Midcap 150, Smallcap 250, and MidSmallcap 400 lists
_MIDCAP_150_SYMBOLS: List[str] = load_symbol_file("niftymidcap.txt")
_SMALLCAP_250_SYMBOLS: List[str] = load_symbol_file("niftysmallcap.txt")
_MIDSMALL_400_SYMBOLS: List[str] = load_symbol_file("niftymidsmall400.txt") or (
    _MIDCAP_150_SYMBOLS + _SMALLCAP_250_SYMBOLS
)

# ═══════════════════════════════════════════════════════════════════════════
# Shared In-Memory Metadata, Deduplicated Sections & Optional Display Cache
# ═══════════════════════════════════════════════════════════════════════════
_meta_lock = threading.RLock()
_meta_refresh_lock = threading.Lock()
_meta_bg_active = False
_meta_last_updated_epoch: float = 0.0
_meta_last_attempt_epoch: float = 0.0
_meta_last_error: Optional[str] = None

# Keyed by canonical symbol:
#   {"symbol": str, "company": str, "market_cap_cr": float|None,
#    "yf_avg_vol": float|None, "yf_avg_vol_10d": float|None, "source": str}
_symbol_meta: Dict[str, Dict[str, Any]] = {}

# Deduplicated section lists
_classified_midcap: List[str] = []
_classified_smallcap: List[str] = []
_classified_midsmall400: List[str] = []
_midcap_canon_set: Set[str] = set()
_smallcap_canon_set: Set[str] = set()
_midsmall400_canon_set: Set[str] = set()
_all_tracked_symbols: List[str] = []


def _seed_initial_symbols() -> None:
    """Seeds symbol metadata with local constituent files so everything is ready on boot."""
    with _meta_lock:
        for sym in UNIVERSE_NIFTY500 + _MIDCAP_150_SYMBOLS + _SMALLCAP_250_SYMBOLS + _MIDSMALL_400_SYMBOLS:
            canon = canonical_symbol(sym)
            if canon not in _symbol_meta:
                _symbol_meta[canon] = {
                    "symbol": sym if sym in _NIFTY500_RAW_SET else canon,
                    "company": BASE_COMPANY_NAMES.get(sym) or BASE_COMPANY_NAMES.get(canon) or f"{canon} Ltd.",
                    "market_cap_cr": None,
                    "yf_avg_vol": None,
                    "yf_avg_vol_10d": None,
                    "source": "curated_csv",
                }
        rebuild_classifications()


def rebuild_classifications() -> None:
    """
    Partitions the curated NSE lists strictly by priority & canonical deduplication:
      - Priority 1: Nifty 500        (nifty500.txt — completely untouched)
      - Priority 2: Midcap 150       (niftymidcap.txt minus Nifty 500)
      - Priority 3: Smallcap 250     (niftysmallcap.txt minus Nifty 500 & Midcap 150)
      - Section 4:  MidSmallcap 400  (niftymidsmall400.txt minus Nifty 500)

    No Market Cap or Avg Volume rejection filters are applied to Midcap/Smallcap/400.
    """
    global _classified_midcap, _classified_smallcap, _classified_midsmall400
    global _midcap_canon_set, _smallcap_canon_set, _midsmall400_canon_set, _all_tracked_symbols

    with _meta_lock:
        # Priority 1: Nifty 500 owns all of its tickers and canonical aliases
        assigned_canon: Set[str] = set(_NIFTY500_CANON_SET)

        # Priority 2: Midcap 150 (excluding Nifty 500)
        midcap_list: List[str] = []
        midcap_set: Set[str] = set()
        for sym in _MIDCAP_150_SYMBOLS:
            canon = canonical_symbol(sym)
            if not canon or sym in _NIFTY500_RAW_SET or canon in assigned_canon:
                continue
            assigned_canon.add(canon)
            midcap_set.add(canon)
            midcap_list.append(sym)

        # Priority 3: Smallcap 250 (excluding Nifty 500 and Midcap 150)
        smallcap_list: List[str] = []
        smallcap_set: Set[str] = set()
        for sym in _SMALLCAP_250_SYMBOLS:
            canon = canonical_symbol(sym)
            if not canon or sym in _NIFTY500_RAW_SET or canon in assigned_canon:
                continue
            assigned_canon.add(canon)
            smallcap_set.add(canon)
            smallcap_list.append(sym)

        # Section 4: MidSmallcap 400 (all non-Nifty-500 symbols from the curated 400 list)
        midsmall400_list: List[str] = []
        midsmall400_set: Set[str] = set()
        for sym in _MIDSMALL_400_SYMBOLS:
            canon = canonical_symbol(sym)
            if not canon or sym in _NIFTY500_RAW_SET or canon in _NIFTY500_CANON_SET or canon in midsmall400_set:
                continue
            midsmall400_set.add(canon)
            midsmall400_list.append(sym)

        _classified_midcap = midcap_list
        _classified_smallcap = smallcap_list
        _classified_midsmall400 = midsmall400_list
        _midcap_canon_set = midcap_set
        _smallcap_canon_set = smallcap_set
        _midsmall400_canon_set = midsmall400_set

        # Combined tracked universe for candle caching (only ~575-590 total unique tickers!)
        tracked: List[str] = []
        seen_tracked: Set[str] = set()
        for sym in UNIVERSE_NIFTY500 + midcap_list + smallcap_list + midsmall400_list:
            if sym not in seen_tracked:
                seen_tracked.add(sym)
                tracked.append(sym)
        _all_tracked_symbols = tracked


def load_metadata_cache() -> bool:
    """Loads persisted Yahoo display Market Cap metadata cache from disk if available."""
    global _meta_last_updated_epoch
    target = None
    if os.path.exists(META_CACHE_GZ_FILE):
        target = META_CACHE_GZ_FILE
    elif os.path.exists(META_FALLBACK_GZ_FILE):
        target = META_FALLBACK_GZ_FILE

    if not target:
        return False

    try:
        with gzip.open(target, "rt", encoding="utf-8") as f:
            payload = json.load(f)
        records = payload.get("symbols", {})
        saved_epoch = float(payload.get("saved_at_epoch") or 0.0)
        with _meta_lock:
            for canon, rec in records.items():
                if not isinstance(rec, dict):
                    continue
                c_key = canonical_symbol(canon)
                if c_key not in _symbol_meta:
                    continue
                existing = _symbol_meta[c_key]
                comp = BASE_COMPANY_NAMES.get(c_key) or rec.get("company") or existing.get("company") or f"{c_key} Ltd."
                _symbol_meta[c_key] = {
                    "symbol": str(existing.get("symbol") or rec.get("symbol") or c_key).upper(),
                    "company": str(comp),
                    "market_cap_cr": float(rec["market_cap_cr"]) if rec.get("market_cap_cr") is not None else None,
                    "yf_avg_vol": float(rec["yf_avg_vol"]) if rec.get("yf_avg_vol") is not None else None,
                    "yf_avg_vol_10d": float(rec["yf_avg_vol_10d"]) if rec.get("yf_avg_vol_10d") is not None else None,
                    "source": rec.get("source", "cache"),
                }
            _meta_last_updated_epoch = saved_epoch
            rebuild_classifications()
        print(
            f"Loaded index metadata cache ({len(_symbol_meta)} symbols; "
            f"Midcap150_excl={len(_classified_midcap)}, Smallcap250_excl={len(_classified_smallcap)}, "
            f"MidSmall400_excl={len(_classified_midsmall400)})."
        )
        return True
    except Exception as exc:
        print(f"Warning: Could not load metadata cache ({exc})")
        return False


def save_metadata_cache() -> None:
    """Atomically saves universe display metadata cache to disk."""
    with _meta_lock:
        snapshot = {k: dict(v) for k, v in _symbol_meta.items()}
        saved_epoch = _meta_last_updated_epoch or time.time()

    payload = {
        "schema_v": 2,
        "saved_at_epoch": saved_epoch,
        "symbols": snapshot,
    }
    target_path = META_CACHE_GZ_FILE if os.path.isdir(PERSISTENT_DIR) else META_FALLBACK_GZ_FILE
    tmp_path = target_path + ".tmp"
    try:
        with gzip.open(tmp_path, "wt", compresslevel=1, encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        if os.path.exists(target_path):
            os.replace(tmp_path, target_path)
        else:
            os.rename(tmp_path, target_path)
    except Exception as exc:
        print(f"Warning: Could not save metadata cache ({exc})")
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        gc.collect()


def _init_yahoo_crumb_session() -> Tuple[Optional[requests.Session], Optional[str]]:
    """Initializes a pooled Yahoo Finance session with valid cookies and crumb token."""
    s = requests.Session()
    adapter = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=1)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({
        "User-Agent": _BROWSER_UA,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
    })
    for seed_url in ("https://fc.yahoo.com", "https://finance.yahoo.com"):
        try:
            s.get(seed_url, allow_redirects=True, timeout=4)
            if s.cookies:
                break
        except Exception:
            continue

    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            r = s.get(f"https://{host}/v1/test/getcrumb", timeout=5)
            crumb = r.text.strip()
            if r.status_code == 200 and crumb and "<" not in crumb:
                return s, crumb
        except Exception:
            continue
    return None, None


def _fetch_yahoo_market_caps(
    symbols: List[str],
    batch_size: int = 100,
    max_workers: int = 4,
) -> Dict[str, Dict[str, Any]]:
    """
    Concurrently fetches display Market Cap (INR Cr) & Yahoo volume in batches of 100
    strictly for the curated tracked tickers (typically ~5–6 fast batches total).
    """
    results: Dict[str, Dict[str, Any]] = {}
    if not symbols:
        return results

    yf_session, crumb = _init_yahoo_crumb_session()
    if yf_session is None or not crumb:
        return results

    canon_list: List[str] = []
    seen_c: Set[str] = set()
    for sym in symbols:
        c = canonical_symbol(sym)
        if c and c not in seen_c:
            seen_c.add(c)
            canon_list.append(c)

    chunks = [canon_list[idx : idx + batch_size] for idx in range(0, len(canon_list), batch_size)]
    hosts = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
    crumb_lock = threading.Lock()
    state = {"session": yf_session, "crumb": crumb}

    def _fetch_chunk(batch_idx: int, chunk: List[str]) -> Dict[str, Dict[str, Any]]:
        chunk_out: Dict[str, Dict[str, Any]] = {}
        tickers = [f"{c}.NS" for c in chunk]
        payload = None

        for attempt in range(2):
            host = hosts[(batch_idx + attempt) % 2]
            with crumb_lock:
                cur_s = state["session"]
                cur_crumb = state["crumb"]
            try:
                resp = cur_s.get(
                    f"https://{host}/v7/finance/quote",
                    params={"symbols": ",".join(tickers), "crumb": cur_crumb},
                    timeout=8,
                )
                if resp.status_code == 200:
                    payload = resp.json()
                    break
                if resp.status_code in (401, 403):
                    with crumb_lock:
                        if state["crumb"] == cur_crumb:
                            new_s, new_crumb = _init_yahoo_crumb_session()
                            if new_s is not None and new_crumb:
                                state["session"] = new_s
                                state["crumb"] = new_crumb
                        continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(0.2 + random.uniform(0.05, 0.2))
                    continue
            except Exception:
                time.sleep(0.1)

        if not payload:
            return chunk_out

        for q in payload.get("quoteResponse", {}).get("result", []):
            raw_sym = str(q.get("symbol") or "").upper()
            if not raw_sym:
                continue
            canon = canonical_symbol(raw_sym)
            currency = str(q.get("currency") or "INR").upper()
            mcap_raw = q.get("marketCap")
            mcap_cr: Optional[float] = None
            if mcap_raw is not None and currency == "INR":
                try:
                    mcap_val = float(mcap_raw)
                    if mcap_val > 0:
                        mcap_cr = round(mcap_val / 1e7, 2)
                except (TypeError, ValueError):
                    mcap_cr = None

            def _to_pos_float(val) -> Optional[float]:
                if val is None:
                    return None
                try:
                    fv = float(val)
                    return fv if fv > 0 else None
                except (TypeError, ValueError):
                    return None

            v3m = _to_pos_float(q.get("averageDailyVolume3Month"))
            v10d = _to_pos_float(q.get("averageDailyVolume10Day"))
            yf_avg_vol = v3m if v3m is not None else v10d

            comp = str(q.get("longName") or q.get("shortName") or "").strip()
            chunk_out[canon] = {
                "market_cap_cr": mcap_cr,
                "yf_avg_vol": yf_avg_vol,
                "yf_avg_vol_10d": v10d,
                "company": comp,
            }
        return chunk_out

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futs = [executor.submit(_fetch_chunk, i, ch) for i, ch in enumerate(chunks)]
        for fut in as_completed(futs):
            try:
                results.update(fut.result())
            except Exception:
                pass

    return results


def refresh_universe_metadata(force: bool = False) -> bool:
    """
    Lightweight non-blocking display enrichment: fetches Yahoo Market Cap (INR Cr) ONLY for
    tracked Nifty 500 / Midcap 150 / Smallcap 250 / MidSmallcap 400 tickers (~6 batches total).
    Never downloads NSE EQUITY_L.csv and never alters index constituent membership.
    """
    global _meta_last_updated_epoch, _meta_last_attempt_epoch, _meta_last_error

    if not _meta_refresh_lock.acquire(blocking=False):
        return False

    try:
        now_ts = time.time()
        if not force:
            if _meta_last_updated_epoch > 0 and (now_ts - _meta_last_updated_epoch) < META_REFRESH_TTL_SEC:
                return False
            if _meta_last_attempt_epoch > 0 and (now_ts - _meta_last_attempt_epoch) < META_RETRY_COOLDOWN_SEC:
                return False

        _meta_last_attempt_epoch = now_ts
        tracked = get_all_tracked_symbols()
        yf_quotes = _fetch_yahoo_market_caps(tracked)
        if not yf_quotes:
            _meta_last_error = "Yahoo Finance quote metadata temporarily unavailable."
            return False

        with _meta_lock:
            for s in tracked:
                canon = canonical_symbol(s)
                existing = _symbol_meta.get(canon, {})
                yf_rec = yf_quotes.get(canon, {})
                comp = (
                    BASE_COMPANY_NAMES.get(s)
                    or BASE_COMPANY_NAMES.get(canon)
                    or existing.get("company")
                    or yf_rec.get("company")
                    or f"{canon} Ltd."
                )
                mcap_cr = yf_rec.get("market_cap_cr")
                if mcap_cr is None:
                    mcap_cr = existing.get("market_cap_cr")
                yf_avg_vol = yf_rec.get("yf_avg_vol")
                if yf_avg_vol is None:
                    yf_avg_vol = existing.get("yf_avg_vol")
                yf_avg_vol_10d = yf_rec.get("yf_avg_vol_10d")
                if yf_avg_vol_10d is None:
                    yf_avg_vol_10d = existing.get("yf_avg_vol_10d")

                _symbol_meta[canon] = {
                    "symbol": existing.get("symbol") or s,
                    "company": comp,
                    "market_cap_cr": mcap_cr,
                    "yf_avg_vol": yf_avg_vol,
                    "yf_avg_vol_10d": yf_avg_vol_10d,
                    "source": "yahoo_quote" if yf_rec.get("market_cap_cr") is not None else existing.get("source", "curated_csv"),
                }

            _meta_last_updated_epoch = time.time()
            _meta_last_error = None

        save_metadata_cache()
        return True
    except Exception as exc:
        _meta_last_error = str(exc)
        return False
    finally:
        _meta_refresh_lock.release()


def ensure_metadata_warm(blocking: bool = False, on_complete: Optional[Any] = None) -> None:
    """Refreshes optional display Market Cap metadata in the background (non-blocking)."""
    global _meta_bg_active
    now_ts = time.time()
    is_stale = (
        _meta_last_updated_epoch <= 0
        or (now_ts - _meta_last_updated_epoch) >= META_REFRESH_TTL_SEC
    )
    if not is_stale:
        return
    if _meta_last_attempt_epoch > 0 and (now_ts - _meta_last_attempt_epoch) < META_RETRY_COOLDOWN_SEC:
        return

    if blocking:
        updated = refresh_universe_metadata(force=False)
        if updated and on_complete:
            on_complete()
        return

    with _meta_lock:
        if _meta_bg_active:
            return
        _meta_bg_active = True

    def _worker():
        global _meta_bg_active
        updated = False
        try:
            updated = refresh_universe_metadata(force=False)
        finally:
            with _meta_lock:
                _meta_bg_active = False
        if updated and on_complete:
            on_complete()

    threading.Thread(target=_worker, daemon=True).start()


def get_universe(index_param: str) -> List[str]:
    """Returns the active symbol list for the requested scanner section."""
    norm = normalize_index_param(index_param)
    with _meta_lock:
        if norm == "nifty50":
            return list(UNIVERSE_NIFTY50)
        if norm == "nifty100":
            return list(UNIVERSE_NIFTY100)
        if norm == "midcap":
            return list(_classified_midcap)
        if norm == "smallcap":
            return list(_classified_smallcap)
        if norm == "midsmall400":
            return list(_classified_midsmall400)
        return list(UNIVERSE_NIFTY500)


def get_all_tracked_symbols() -> List[str]:
    """Returns deduplicated union of Nifty 500 + curated Midcap 150 / Smallcap 250 / MidSmallcap 400."""
    with _meta_lock:
        return list(_all_tracked_symbols)


def get_symbol_section(symbol: str) -> str:
    """Returns canonical priority section ('nifty500', 'midcap', 'smallcap', 'midsmall400', or 'other')."""
    sym_u = (symbol or "").strip().upper()
    canon = canonical_symbol(sym_u)
    if sym_u in _NIFTY500_RAW_SET or canon in _NIFTY500_CANON_SET:
        return "nifty500"
    with _meta_lock:
        if canon in _midcap_canon_set:
            return "midcap"
        if canon in _smallcap_canon_set:
            return "smallcap"
        if canon in _midsmall400_canon_set:
            return "midsmall400"
    return "other"


def get_download_priority_key(symbol: str) -> Tuple[int, float]:
    """
    Downloads uncached Midcap 150 & Smallcap 250 tickers (~75-85 symbols total) before Nifty 500 deltas,
    so new index sections become ready within seconds.
    """
    sec = get_symbol_section(symbol)
    if sec == "midcap":
        return (0, 0.0)
    if sec in ("smallcap", "midsmall400"):
        return (1, 0.0)
    if sec == "nifty500":
        return (2, 0.0)
    return (3, 0.0)


def get_company_name(symbol: str) -> str:
    """Resolves human-readable company name from curated CSV map or cached Yahoo metadata."""
    sym = (symbol or "").strip().upper()
    if sym in BASE_COMPANY_NAMES:
        return BASE_COMPANY_NAMES[sym]
    canon = canonical_symbol(sym)
    if canon in BASE_COMPANY_NAMES:
        return BASE_COMPANY_NAMES[canon]
    with _meta_lock:
        rec = _symbol_meta.get(canon)
        if rec and rec.get("company"):
            return rec["company"]
    return f"{sym} Ltd."


def get_symbol_metadata(symbol: str) -> Dict[str, Any]:
    """Returns display metadata dict (market_cap_cr, company, yf_avg_vol) for a symbol."""
    canon = canonical_symbol(symbol)
    with _meta_lock:
        rec = _symbol_meta.get(canon)
        return dict(rec) if rec else {}


def get_market_cap_cr(symbol: str) -> Optional[float]:
    """Returns cached Market Capitalization in INR Crore for a symbol, or None if unavailable."""
    canon = canonical_symbol(symbol)
    with _meta_lock:
        rec = _symbol_meta.get(canon)
        if not rec:
            return None
        val = rec.get("market_cap_cr")
        return float(val) if val is not None else None


def passes_section_eligibility(
    symbol: str,
    index_param: str,
    daily_candles: Optional[list],
    seen_canon: Optional[Set[str]] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Enforces strict section priority & canonical NSE-symbol deduplication across sections:
      - Nifty 500 ('nifty500', 'nifty100', 'nifty50'): completely preserved untouched.
      - Midcap 150 ('midcap'): excludes Nifty 500 & canonical aliases.
      - Smallcap 250 ('smallcap'): excludes Nifty 500 & Midcap 150 & canonical aliases.
      - MidSmallcap 400 ('midsmall400'): non-Nifty-500 subset of curated 400 list, canonically deduplicated.

    Does NOT reject stocks based on Market Capitalization or extra share-volume cutoffs.
    """
    norm = normalize_index_param(index_param)
    sym_upper = (symbol or "").strip().upper()
    canon = canonical_symbol(sym_upper)

    if norm not in ("midcap", "smallcap", "midsmall400"):
        if seen_canon is not None:
            if canon in seen_canon:
                return False, "Duplicate symbol."
            seen_canon.add(canon)
        return True, None

    # 1. Strict Priority 1 Guard: Nifty 500 stocks NEVER appear in Midcap/Smallcap/400
    if sym_upper in _NIFTY500_RAW_SET or canon in _NIFTY500_CANON_SET:
        return False, "Excluded: belongs to Nifty 500 (Priority 1)."

    with _meta_lock:
        if norm == "smallcap" and canon in _midcap_canon_set:
            return False, "Excluded: belongs to Midcap 150 (Priority 2)."
        allowed_set = (
            _midcap_canon_set if norm == "midcap"
            else (_smallcap_canon_set if norm == "smallcap" else _midsmall400_canon_set)
        )

    if canon not in allowed_set:
        return False, f"Excluded: symbol not in curated {norm} universe."

    if seen_canon is not None:
        if canon in seen_canon:
            return False, "Excluded: duplicate canonical NSE symbol."
        seen_canon.add(canon)
    return True, None


def get_metadata_summary() -> Dict[str, Any]:
    """Returns diagnostic counts for /api/universe and /api/cache-status."""
    with _meta_lock:
        mcap_known = sum(1 for rec in _symbol_meta.values() if rec.get("market_cap_cr") is not None)
        total_known = len(_symbol_meta)
        return {
            "nifty500_count": len(UNIVERSE_NIFTY500),
            "midcap_count": len(_classified_midcap),
            "smallcap_count": len(_classified_smallcap),
            "midsmall400_count": len(_classified_midsmall400),
            "total_tracked_symbols": len(_all_tracked_symbols),
            "total_nse_symbols": total_known,
            "mcap_known_count": mcap_known,
            "mcap_missing_count": total_known - mcap_known,
            "meta_ready": True,
            "meta_bg_active": _meta_bg_active,
            "meta_last_error": _meta_last_error,
        }


def set_symbol_metadata_for_test(records: Dict[str, Dict[str, Any]], replace: bool = True) -> None:
    """Test helper to populate optional market-cap/company display metadata deterministically."""
    global _meta_last_updated_epoch
    with _meta_lock:
        if replace:
            _symbol_meta.clear()
        for sym, rec in records.items():
            sym_u = str(sym).strip().upper()
            canon = canonical_symbol(sym_u)
            mcap = rec.get("market_cap_cr")
            _symbol_meta[canon] = {
                "symbol": str(rec.get("symbol") or sym_u).upper(),
                "company": str(rec.get("company") or BASE_COMPANY_NAMES.get(canon) or f"{sym_u} Ltd."),
                "market_cap_cr": float(mcap) if mcap is not None else None,
                "yf_avg_vol": float(rec["yf_avg_vol"]) if rec.get("yf_avg_vol") is not None else None,
                "yf_avg_vol_10d": float(rec["yf_avg_vol_10d"]) if rec.get("yf_avg_vol_10d") is not None else None,
                "source": "test",
            }
        _meta_last_updated_epoch = time.time()
        rebuild_classifications()


# Initialize all curated sections immediately from local files, then restore optional MCap display cache
_seed_initial_symbols()
load_metadata_cache()
