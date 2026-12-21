import hashlib
import json
import unittest
from unittest.mock import patch
import owner_prerace as a
from csv_intake import HEADERS

def digest(p):
    return hashlib.sha256(json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()

class ReceiptTests(unittest.TestCase):
    def test_clean_and_contaminated(self):
        raw=b"fixture"
        sha=hashlib.sha256(raw).hexdigest()
        def csv(kind,**kw):
            return dict.fromkeys(HEADERS[kind],"") | {"競馬場":"帯広ば","競走年月日":"20261221","レース番号":"1"} | kw
        p={"race_id":"NAR|2026-12-21|03|01","archive_filename":a.NAME,"archive_sha256":sha,
           "received_at":a.OBSERVED,"provenance":"local_archive_receipt","roster_complete":True,
           "official_finality_proven":False,"prerace_observation_proven":False,"result_fields_present":False,
           "race":csv("racelist",頭数="2"),"runners":[csv("horselist",馬番="1",馬名="甲"),csv("horselist",馬番="2",馬名="乙")],"paybacks":[]}
        def capture(*args,**kw):
            kw["capture_sink"].append({"payload":p,"sha256":digest(p)})
        with patch.object(a,"APPROVED_SHA",sha),patch.object(a,"inspect_archive",capture):
            rows=a.build_rows(a.NAME,raw,sha)
            self.assertEqual(len(rows),1)
            self.assertEqual(a.check_prerace(rows[0]),p["race_id"])
            with self.assertRaises(ValueError):
                a.build_rows(a.NAME,b"changed",sha)
            with self.assertRaises(ValueError):
                a.build_rows(a.NAME,raw,sha,approval="UNKNOWN")
            altered = rows[0][:]
            data = json.loads(altered[7])
            data["acceptance_approval"] = "UNKNOWN"
            altered[7] = json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
            altered[8] = hashlib.sha256(altered[7].encode()).hexdigest()
            with self.assertRaises(ValueError):
                a.check_prerace(altered)
            p["runners"][0]["着順"]="1"
            self.assertEqual(a.build_rows(a.NAME,raw,sha),[])
if __name__=="__main__":
    unittest.main()
