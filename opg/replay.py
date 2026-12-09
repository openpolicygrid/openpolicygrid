"""Export a visual playback of recorded world states, not a re-simulation."""
import argparse, json
from pathlib import Path

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("trace", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.trace.open(encoding="utf-8") as stream:
        manifest = json.loads(next(stream))
        if manifest.get("schema") != 1 or manifest.get("type") != "manifest":
            raise ValueError("Unsupported trace")
        frames = [json.loads(line) for line in stream]
    if not frames:
        raise ValueError("No recorded ticks")
    view = Path(__file__).with_name("index.html").read_text()
    start = view.index("<script>")
    script = view[start + 8:view.index("</script>")]
    draw = script[script.index("function draw("):script.index("async function tick(")]
    contents = json.dumps(frames).replace("<", "\\u003c")
    html = view[:start]
    html = html[:html.index('<button id="car">')] + html[html.index('<output id="status"'):html.index('<div id="keys">')]
    html += '<button id="play">Play / pause</button><input id="scrub" type="range" min="0" value="0" aria-label="Replay frame"/>'
    html += """<p>Recorded states only. Other road users will not react to changed actions.</p><script>
    const canvas=document.querySelector('#map'),ctx=canvas.getContext('2d'),session=null,status=document.querySelector('#status');
    """
    html += draw + "\nconst frames=" + contents + ";"
    html += """
    const scrub=document.querySelector('#scrub');
    let index=0,playing=false;
    scrub.max=frames.length-1;
    function show(){
      const f=frames[index];draw(f);scrub.value=index;
      status.textContent=f.backend+' · tick '+f.tick+' · '+f.events.map(e=>e.type).join(', ');
    }
    scrub.oninput=()=>{index=Number(scrub.value);show();};
    document.querySelector('#play').onclick=()=>{if(index===frames.length-1){index=0;show();}playing=!playing;};
    setInterval(()=>{if(!playing)return;if(index+1>=frames.length){playing=false;return;}index++;show();},50);
    show();
    </script></body></html>"""
    with args.output.open("x",encoding="utf-8") as output:
        output.write(html)

if __name__ == "__main__":
    main()
