import csv
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from threading import Event
from rail_studio import console_rail as app
from rail_studio.experiment import enrich,live
from rail_studio.es3_sim import Simulator


def rows():
    for i,pulse in enumerate([100,200,175,0,0,50]):
        yield dict(pc_time=f'2026-12-15T18:00:00.{50*i:03d}+08:00',t_s=i*.05,
                   x_time_s=i*.05+.01,read_ms=20,D100=pulse,D506=2000,D1200=40.,
                   D200=0,D202=0,M21=0,**{f'X{j}':int(j==3 and i==1) for j in range(7)})


class Monitor(unittest.TestCase):
    def test_restart(self):
        for lag in (0,1):
            prev=None
            for i,r in enumerate(rows()):
                pulse=([0,-48116]+[-48116]*lag+[30,162,290,420])[i]
                r.update(D100=pulse,X2=int(i==0),M21=int(i>=2),D202=10 if i>=2 else 0,D506=2624)
                prev=enrich(r,prev,52.493,.05)
                self.assertEqual(prev['path_pulses'],max(pulse,0))

    def test_distance(self):
        data=[]
        for r in rows():
            data.append(enrich(r,data[-1] if data else None,50,.05))
        self.assertEqual(data[2]['segment_mm'],1.5)
        self.assertEqual(data[2]['path_mm'],2.5)
        self.assertAlmostEqual(data[2]['pulse_speed'],-10)
        self.assertIsNone(data[3]['pulse_speed'])
        self.assertEqual(data[-1]['path_mm'],3.5)
        self.assertEqual(data[-1]['segment_mm'],1)
        self.assertEqual(data[-1]['interval_ms'],50)
        self.assertEqual(data[-1]['x_unix_ms']-data[-1]['unix_ms'],10)

    def test_readonly(self):
        class Device(Simulator):
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def sendall(self,packet):
                self.fc.append(packet[7])
                super().sendall(packet)
        s=Device()
        s.fc=[]
        stop=Event()
        with patch('rail_studio.experiment.socket.create_connection',return_value=s):
            stream=live(5,.05,stop)
            row=next(stream)
            stop.set()
            self.assertEqual(list(stream),[])
            self.assertEqual(set(s.fc),{1,2,3})
            self.assertFalse(s.writes)
            self.assertIn('T',row['x_pc_time'])

    def test_export(self):
        with tempfile.TemporaryDirectory() as d,patch.object(app,'live',return_value=rows()):
            dest=Path(d)
            seen=[]
            f,info=app.trial('monitor',app.Task(100,5,50),Event(),seen.append,dest)
            self.assertFalse(info['error'])
            app.export_files(f,dest/'test.csv')
            app.export_files(f,dest/'test.zip')
            with zipfile.ZipFile(dest/'test.zip') as z:
                self.assertEqual(z.read('samples.csv'),(dest/'test.csv').read_bytes())
                self.assertEqual(json.loads(z.read('meta.json'))['path_mm'],3.5)
                self.assertIn('index.html',z.namelist())
            with (f/'events.csv').open(encoding='utf-8-sig') as fp:
                events=list(csv.DictReader(fp))
            self.assertEqual(events[7]['x_unix_ms'],str(seen[1]['x_unix_ms']))
            self.assertEqual(events[7]['sample_id'],'2')
            with self.assertRaises(ValueError):app.export_files(f,f/'samples.csv')

    def test_disconnect(self):
        def broken():
            yield from rows()
            raise ConnectionError("断线")
        with tempfile.TemporaryDirectory() as d,patch.object(app,'live',return_value=broken()):
            f,info=app.trial('monitor',app.Task(100,5),Event(),lambda r:None,Path(d))
            self.assertIn('断线',info['error'])
            self.assertEqual(json.loads((f/'meta.json').read_text(encoding='utf8'))['count'],6)

    def test_window(self):
        root=app.tk.Tk()
        root.withdraw()
        w=app.Window(root)
        try:
            w.mode.current(4)
            w.change()
            w.k=50
            self.assertEqual(w.halt['text'],'停止记录')
            for r in rows():w.q.put(r)
            root.after_cancel(w.poll_id)
            w.poll()
            with patch.object(w.panel.canvas,'winfo_width',return_value=920),patch.object(w.panel.canvas,'winfo_height',return_value=370):
                for i in range(3):
                    w.panel.which.current(i)
                    w.panel.draw()
                    self.assertGreater(len(w.panel.canvas.find_all()),30)
        finally:
            root.after_cancel(w.poll_id)
            root.destroy()

