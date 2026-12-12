"""Project-local Arduino sketch storage and tool discovery."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from .project import atomic_write


SOURCE_EXT = {'.ino', '.pde', '.c', '.cpp', '.s', '.h', '.hpp', '.hh', '.tpp', '.ipp'}
IMAGE_EXT = {'.hex', '.bin', '.uf2', '.elf', '.eep'}
UNO = 'arduino:avr:uno'
STARTER = '''// ArmStudio firmware example: a serial heartbeat, 115200 baud.
void setup() {
  Serial.begin(115200);
}

void loop() {
  Serial.print("ArmStudio tick ");
  Serial.println(millis());
  delay(1000);
}
'''


def find_cli():
    local = Path(os.environ.get('LOCALAPPDATA', Path.home()))
    ide = Path(os.environ.get('ProgramFiles', 'C:/Program Files'))
    candidates = [os.environ.get('ARMSTUDIO_ARDUINO_CLI'),
                  local/'ArmStudio/toolchains/arduino-cli-1.6.0/arduino-cli.exe',
                  shutil.which('arduino-cli'), ide/'Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe',
                  local/'Programs/Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe']
    return next((Path(c).resolve() for c in candidates if c and Path(c).is_file()), None)


def inside(path, root):
    p = Path(path).resolve()
    if not p.is_relative_to(root.resolve()):
        raise ValueError(f'路径超出项目目录：{path}')
    return p


def check_name(name):
    if (not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}', name)
            or name.endswith('.') or Path(name).is_reserved() or name.casefold() == 'builds'):
        raise ValueError('草图名称限 1–63 个英文、数字、下划线、点或短横线，需符合 Arduino 文件命名规则')
    return name


class Sketchbook:
    def __init__(self, project):
        self.root = inside(project.root / 'firmware', project.root)
        self.root.mkdir(exist_ok=True)
        self.config = inside(self.root/'settings.json', self.root)

    def settings(self):
        if not self.config.exists():
            return {}
        result = json.loads(self.config.read_text(encoding='utf-8-sig'))
        if not isinstance(result, dict):
            raise ValueError('firmware/settings.json 格式有误')
        return result

    def remember(self, primary, fqbn):
        selected = inside(primary, self.root).relative_to(self.root).as_posix() if primary else None
        data = {'sketch': selected, 'fqbn': fqbn}
        atomic_write(self.config, (json.dumps(data, ensure_ascii=False, indent=2)+'\n').encode('utf8'))

    def projects(self):
        return sorted(
            inside(d/(d.name+'.ino'), self.root) for d in self.root.iterdir()
            if d.is_dir() and (d/(d.name+'.ino')).is_file())

    def create(self, name):
        path = inside(self.root/check_name(name), self.root)
        path.mkdir(exist_ok=False)
        primary = path/(name+'.ino')
        atomic_write(primary, STARTER.encode())
        return primary

    def open_or_import(self, chosen):
        chosen = Path(chosen).resolve(strict=True)
        if chosen.suffix.lower() != '.ino' or chosen.stem != chosen.parent.name:
            raise ValueError('请选择与草图文件夹同名的主 .ino 文件')
        source = chosen.parent
        check_name(source.name)
        if source.parent == self.root:
            return inside(chosen, self.root)
        dest = inside(self.root/source.name, self.root)
        if dest.exists():
            raise FileExistsError(f'项目已有同名草图 {source.name}，可打开项目中现有文件或在源处改名')
        if self.root.is_relative_to(source):
            raise ValueError('不能把包含本项目的目录作为草图导入')
        # Preserve a complete sketch, including local headers, src/, data/ and build profiles.
        def ignore(folder, names):
            skipped = set(names) & {'.git', 'build', 'builds', '__pycache__'}
            for n in set(names) - skipped:
                item = Path(folder)/n
                if item.is_symlink() or item.is_junction() or not item.resolve().is_relative_to(source):
                    raise ValueError(f'请先把链接资源复制为草图内的实际文件：{item}')
            return skipped
        with TemporaryDirectory(dir=self.root) as tmp:
            stage = Path(tmp)/source.name
            shutil.copytree(source, stage, ignore=ignore)
            stage.rename(dest)
        return dest/chosen.name

    def sources(self, primary):
        folder = inside(primary, self.root).parent
        paths = [*folder.iterdir()]
        if (folder/'src').is_dir():
            paths.extend((folder/'src').rglob('*'))
        other = sorted(inside(p, folder) for p in paths if p.is_file() and p.suffix.lower() in SOURCE_EXT and p != primary)
        return [primary, *other]

    def save_source(self, primary, source, text):
        if source not in self.sources(primary):
            raise ValueError('文件已移动，请重新打开草图')
        atomic_write(inside(source, self.root), text.encode('utf8'))

    def export(self, primary, fqbn, stage, log):
        files = sorted(p for p in Path(stage).rglob('*') if p.is_file() and p.suffix.lower() in IMAGE_EXT)
        if not files:
            raise ValueError('编译器正常返回，但输出目录没有固件文件')
        dest = inside(self.root/'builds'/primary.stem, self.root)
        dest.mkdir(parents=True, exist_ok=True)
        tag = datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid4().hex[:6]
        with TemporaryDirectory(dir=dest) as tmp:
            products = Path(tmp)/'products'
            products.mkdir()
            for f in files:
                target=products/f.relative_to(stage)
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(f,target)
            (products/'build.txt').write_text(f'FQBN {fqbn}\n{log}\n', encoding='utf8')
            products.rename(dest/tag)
        return dest/tag

