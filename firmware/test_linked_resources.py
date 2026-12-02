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

def _project(root, name, links, macros=None):
    """A CCS-like project folder with file links: links = [(name, real path)]."""
    p=root/('p_'+name); p.mkdir(parents=True)
    body=''.join(f'<link><name>{n}</name><type>1</type><locationURI>{r}</locationURI></link>' for n,r in links)
    (p/'.project').write_text(f'<projectDescription><linkedResources>{body}</linkedResources></projectDescription>')
    return p


class LinkedFileDirectories(unittest.TestCase):
    """2026-12-02: the app and boot ESCape32 projects link the same file names to different folders; a guessed directory must not
    silently give the first link."""
    def setUp(self):
        self.td=tempfile.TemporaryDirectory(); root=Path(self.td.name).resolve(); self.root=root
        (root/'src').mkdir(); (root/'boot'/'src').mkdir(parents=True); (root/'mcu').mkdir()
        for f in (root/'src'/'io.c', root/'src'/'main.c', root/'boot'/'src'/'io.c', root/'src'/'original.c', root/'mcu'/'io.c'):
            f.write_text('x')
        self.app=_project(root,'app',[('io.c',root/'src'/'io.c'),('main.c',root/'src'/'main.c'),('renamed.c',root/'src'/'original.c')])
        self.boot=_project(root,'boot',[('io.c',root/'boot'/'src'/'io.c')])

    def tearDown(self):
        self.td.cleanup()

    def test_own_names_and_directory_tails_still_resolve(self):
        r=self.root
        for q in ('io.c','src/io.c','./io.c','src//io.c', str(r/'src'/'io.c')):
            self.assertEqual(resolve_in_project(self.app,q),(r/'src'/'io.c').resolve(), q)
        self.assertEqual(resolve_in_project(self.boot,'boot/src/io.c'),(r/'boot'/'src'/'io.c').resolve())
        self.assertEqual(resolve_in_project(self.boot,'src/io.c'),(r/'boot'/'src'/'io.c').resolve())

    def test_a_guessed_other_directory_is_not_the_linked_file(self):
        for q in ('boot/src/io.c','solutions/foo/io.c','drivers/main.c','source/io.c','xsrc/io.c','/abs/other/main.c','src/../io.c'):
            self.assertIsNone(resolve_in_project(self.app,q), q)

    def test_existing_absolute_path_of_the_other_project_file_still_resolves(self):
        r=self.root
        self.assertEqual(resolve_in_project(self.app,str(r/'boot'/'src'/'io.c')),(r/'boot'/'src'/'io.c').resolve())

    def test_renamed_alias_resolves_by_its_directory_tail(self):
        r=self.root
        self.assertEqual(resolve_in_project(self.app,'renamed.c'),(r/'src'/'original.c').resolve())
        self.assertEqual(resolve_in_project(self.app,'src/renamed.c'),(r/'src'/'original.c').resolve())

    def test_two_different_targets_for_one_name_give_no_answer(self):
        r=self.root
        both=_project(r,'both',[('io.c',r/'src'/'io.c'),('io.c',r/'mcu'/'io.c')])
        self.assertIsNone(resolve_in_project(both,'io.c'))
        self.assertEqual(resolve_in_project(both,'mcu/io.c'),(r/'mcu'/'io.c').resolve())
        twice=_project(r,'twice',[('io.c',r/'src'/'io.c'),('alias_io.c',r/'src'/'io.c')])
        self.assertEqual(resolve_in_project(twice,'io.c'),(r/'src'/'io.c').resolve())

    def test_a_link_whose_target_is_missing_is_skipped(self):
        r=self.root
        p=_project(r,'gone',[('io.c',r/'nowhere'/'io.c')])
        self.assertIsNone(resolve_in_project(p,'io.c'))

    def test_same_name_candidates_are_advisory_and_bounded(self):
        from linked_resources import same_name_candidates
        r=self.root; proj=r/'proj'; (proj/'a'/'b').mkdir(parents=True); (proj/'SDKDocs').mkdir(); (proj/'.git').mkdir()
        for f in (proj/'hal.h', proj/'a'/'hal.h', proj/'a'/'b'/'hal.h', proj/'SDKDocs'/'hal.h', proj/'.git'/'hal.h', proj/'a'/'dshot_hal.h'):
            f.write_text('x')
        got,more=same_name_candidates(proj,'solutions/x/include/hal.h')
        self.assertEqual(got,['hal.h','a/hal.h','a/b/hal.h']); self.assertFalse(more)
        got,more=same_name_candidates(proj,'hal.h',limit=2)
        self.assertEqual(got,['hal.h','a/hal.h']); self.assertTrue(more)
        self.assertEqual(same_name_candidates(proj,'missing.h'),([],False))
        got,more=same_name_candidates(proj,'hal.h',scan_limit=1)
        self.assertTrue(more)
        self.assertEqual(same_name_candidates(self.app,'x/io.c')[0],['io.c -> '+str(r/'src'/'io.c')])


if __name__=='__main__': unittest.main()
