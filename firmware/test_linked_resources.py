import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from linked_resources import linked_resources, resolve_in_project

class LinkedResourcesTest(unittest.TestCase):
    def test_macro_file_and_folder_links(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); project=root/'p'; source=root/'src'; nested=source/'nested'
            project.mkdir(); nested.mkdir(parents=True); (source/'io.c').write_text('int io;'); (nested/'x.h').write_text('')
            (project/'.project').write_text('''<projectDescription><linkedResources><link><name>io.c</name><type>1</type><locationURI>SRC/io.c</locationURI></link><link><name>sdk</name><type>2</type><locationURI>SDK</locationURI></link></linkedResources></projectDescription>''')
            (project/'.cproject').write_text(f'''<cproject><storageModule><stringMacro name="SRC" value="{source}"/></storageModule></cproject>''')
            (project/'.settings').mkdir(); (project/'.settings'/'org.eclipse.cdt.core.prefs').write_text(f'pathvariable.SDK={source}')
            self.assertEqual(resolve_in_project(project,'io.c'),(source/'io.c').resolve())
            self.assertEqual(resolve_in_project(project,'src/io.c'),(source/'io.c').resolve())
            self.assertEqual(resolve_in_project(project,'sdk/nested/x.h'),(nested/'x.h').resolve())
            self.assertTrue(all(x['exists'] for x in linked_resources(project)))
    def test_real_boot_project_when_present(self):
        p=Path('/home/andre/workspace_ccstheia/drone/escape32_boot_mspm0g3507_gcc')
        if p.exists():
            self.assertEqual(resolve_in_project(p,'io.c'),Path('/home/andre/workspace_ccstheia/escape32_msp/boot/src/io.c'))

if __name__=='__main__': unittest.main()
