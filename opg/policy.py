"""Example external controller. No access to simulator internals."""
import argparse, json, math, time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

def act(role, o):
    ego = o["ego"]
    road = o["road"]
    distance = road["crossing_x"] - ego["x"]
    if role == "car":
        danger = -1 < distance < 13 and any(x["role"] == "walker" and
                 abs(x["x"]-road["crossing_x"]) < 2.5 and
                 abs(x["y"]-road.get("center_y",0)) < road["half_width"]+1 for x in o["nearby"])
        brake = danger or distance < -10
        return dict(steer=0, throttle=0 if brake else .45, brake=1 if brake else 0)
    y = ego["y"] - road.get("center_y",0)
    danger = any(x["role"]=="car" and 0 < road["crossing_x"]-x["x"] < 9 and x["speed"] > .5 for x in o["nearby"])
    return dict(dx=0, dy=1, speed=0 if y >= 6 or (y < -road["half_width"] and danger) else 1.6)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("role",choices=["car","walker"])
    p.add_argument("--url",default="http://127.0.0.1:8765")
    p.add_argument("--seconds",type=float,default=60)
    args=p.parse_args()
    token=None
    def call(path,data=None):
        headers={"Content-Type":"application/json"}
        if token:
            headers["Authorization"]="Bearer "+token
        with urlopen(Request(args.url.rstrip("/")+path, data=None if data is None else json.dumps(data).encode(),headers=headers),timeout=2) as f:
            return json.load(f)
    info=call("/join",{"role":args.role,"mode":"policy"});token=info["token"]
    print("Joined as",info["actor"],flush=True)
    deadline=time.monotonic()+args.seconds
    try:
        while time.monotonic()<deadline:
            o=call("/observation")
            if o["ego"]:
                try:
                    call("/action",{"tick":o["tick"]+2,"action":act(args.role,o)})
                except HTTPError as e:
                    detail=json.loads(e.read()).get("error","")
                    if e.code!=400 or "tick" not in detail:
                        raise
            time.sleep(.075)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            call("/leave",{})
        except OSError:
            pass

if __name__=="__main__":
    main()
