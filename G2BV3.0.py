bl_info = {
    "name": "Gerber PCB Importer",
    "author": "PCB Tools",
    "version": (1, 0, 0),
    "blender": (3, 0, 0),
    "location": "File > Import > Gerber PCB",
    "description": "Import Gerber files as 3D PCB models with layer visualization",
    "category": "Import-Export",
}

import bpy
import bmesh
import os
import re
import zipfile
import tempfile
import shutil
from mathutils import Vector
from bpy.props import (
    StringProperty,
    BoolProperty,
    FloatProperty,
    EnumProperty,
    CollectionProperty,
)
from bpy_extras.io_utils import ImportHelper

# Gerber parser utilities
class GerberParser:
    def __init__(self):
        self.apertures = {}
        self.current_aperture = None
        self.current_pos = [0.0, 0.0]
        self.paths = []
        self.flashes = []
        self.regions = []
        self.current_region = None
        self.unit_scale = 1.0  # mm
        self.format_spec = (2, 4)  # Default format
        
    def parse_aperture_definition(self, line):
        """Parse aperture definition like %ADD10C,0.254*%"""
        match = re.match(r'%ADD(\d+)([CRO])(.*?)\*%', line)
        if match:
            code = int(match.group(1))
            shape = match.group(2)
            params = match.group(3).split(',') if match.group(3) else []
            
            aperture = {'shape': shape, 'params': [float(p) for p in params if p]}
            self.apertures[code] = aperture
            
    def parse_coordinate(self, coord_str, axis):
        """Parse Gerber coordinate string"""
        if not coord_str:
            return self.current_pos[0 if axis == 'X' else 1]
        
        # Remove any leading + sign
        coord_str = coord_str.lstrip('+')
        
        integer_digits, decimal_digits = self.format_spec
        total_digits = integer_digits + decimal_digits
        
        # Handle negative numbers
        is_negative = coord_str.startswith('-')
        if is_negative:
            coord_str = coord_str[1:]
        
        # Pad with leading zeros if needed
        coord_str = coord_str.zfill(total_digits)
        
        # Split into integer and decimal parts
        int_part = coord_str[:-decimal_digits] if decimal_digits > 0 else coord_str
        dec_part = coord_str[-decimal_digits:] if decimal_digits > 0 else '0'
        
        value = float(f"{int_part}.{dec_part}")
        if is_negative:
            value = -value
        
        return value * self.unit_scale
    
    def parse_file(self, filepath):
        """Parse a Gerber file"""
        try:
            with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
        except Exception as e:
            print(f"Error reading file: {e}")
            return {'paths': [], 'flashes': [], 'regions': [], 'apertures': {}}
        
        # Parse format specification
        format_match = re.search(r'%FSLAX(\d)(\d)Y(\d)(\d)\*%', content)
        if format_match:
            self.format_spec = (int(format_match.group(1)), int(format_match.group(2)))
            print(f"  Format: {self.format_spec[0]}.{self.format_spec[1]}")
        
        # Parse units
        if '%MOMM*%' in content:
            self.unit_scale = 1.0
            print(f"  Units: MM")
        elif '%MOIN*%' in content:
            self.unit_scale = 25.4
            print(f"  Units: Inches")
        
        lines = content.split('\n')
        in_region = False
        line_errors = 0
        
        for line_num, line in enumerate(lines, 1):
            line = line.strip()
            
            try:
                # Aperture definitions
                if line.startswith('%ADD'):
                    self.parse_aperture_definition(line)
                
                # Aperture selection
                elif line.startswith('D') and line[1:].rstrip('*').isdigit():
                    code = int(line[1:].rstrip('*'))
                    if code >= 10:  # Aperture codes start at 10
                        self.current_aperture = code
                
                # Region mode
                elif line.startswith('G36'):
                    in_region = True
                    self.current_region = []
                elif line.startswith('G37'):
                    if self.current_region:
                        self.regions.append(self.current_region)
                        self.current_region = None
                    in_region = False
                
                # Operations (D01=draw, D02=move, D03=flash)
                elif 'D01' in line or 'D02' in line or 'D03' in line:
                    # Extract X and Y coordinates more carefully
                    x_match = re.search(r'X([+-]?\d+)', line)
                    y_match = re.search(r'Y([+-]?\d+)', line)
                    
                    # Only parse if we have clean number strings
                    try:
                        x = self.parse_coordinate(x_match.group(1) if x_match else None, 'X')
                        y = self.parse_coordinate(y_match.group(1) if y_match else None, 'Y')
                        
                        if 'D01' in line:  # Draw
                            if in_region and self.current_region is not None:
                                self.current_region.append([x, y])
                            else:
                                self.paths.append({
                                    'start': list(self.current_pos),
                                    'end': [x, y],
                                    'aperture': self.current_aperture
                                })
                        elif 'D03' in line:  # Flash
                            self.flashes.append({
                                'pos': [x, y],
                                'aperture': self.current_aperture
                            })
                        
                        self.current_pos = [x, y]
                    except (ValueError, AttributeError) as e:
                        # Skip malformed coordinate lines
                        line_errors += 1
                        if line_errors <= 3:  # Only show first 3 errors
                            print(f"  -> Error parsing line {line_num}: {line[:50]}")
            
            except Exception as e:
                line_errors += 1
                if line_errors <= 3:
                    print(f"  -> Error on line {line_num}: {str(e)}")
        
        if line_errors > 3:
            print(f"  -> ({line_errors - 3} more errors suppressed)")
        
        return {
            'paths': self.paths,
            'flashes': self.flashes,
            'regions': self.regions,
            'apertures': self.apertures
        }

class DrillParser:
    def __init__(self):
        self.tools = {}
        self.holes = []
        
    def parse_file(self, filepath):
        """Parse Excellon drill file"""
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
        
        current_tool = None
        unit_scale = 25.4  # Default to inches
        
        for line in lines:
            line = line.strip()
            
            # Unit specification
            if line == 'METRIC':
                unit_scale = 1.0
            elif line == 'INCH':
                unit_scale = 25.4
            
            # Tool definition
            if line.startswith('T') and 'C' in line:
                match = re.match(r'T(\d+)C([\d.]+)', line)
                if match:
                    tool_num = int(match.group(1))
                    diameter = float(match.group(2)) * unit_scale
                    self.tools[tool_num] = diameter
            
            # Tool selection
            elif line.startswith('T') and line[1:].isdigit():
                current_tool = int(line[1:])
            
            # Hole coordinates
            elif line.startswith('X') and 'Y' in line:
                x_match = re.search(r'X([+-]?[\d.]+)', line)
                y_match = re.search(r'Y([+-]?[\d.]+)', line)
                if x_match and y_match and current_tool:
                    x = float(x_match.group(1)) * unit_scale
                    y = float(y_match.group(1)) * unit_scale
                    diameter = self.tools.get(current_tool, 0.8)
                    self.holes.append({'pos': [x, y], 'diameter': diameter})
        
        return self.holes

# Blender mesh creation
def create_pcb_layer(name, data, color, thickness, z_offset):
    """Create a mesh for a PCB layer"""
    mesh = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    
    bm = bmesh.new()
    
    # Create paths
    for path in data.get('paths', []):
        aperture = data['apertures'].get(path['aperture'])
        if aperture:
            width = aperture['params'][0] if aperture['params'] else 0.254
            create_trace(bm, path['start'], path['end'], width, z_offset, thickness)
    
    # Create flashes (pads)
    for flash in data.get('flashes', []):
        aperture = data['apertures'].get(flash['aperture'])
        if aperture:
            if aperture['shape'] == 'C':  # Circle
                diameter = aperture['params'][0] if aperture['params'] else 0.254
                create_circular_pad(bm, flash['pos'], diameter, z_offset, thickness)
            elif aperture['shape'] == 'R':  # Rectangle
                width = aperture['params'][0] if len(aperture['params']) > 0 else 0.254
                height = aperture['params'][1] if len(aperture['params']) > 1 else width
                create_rectangular_pad(bm, flash['pos'], width, height, z_offset, thickness)
    
    # Create regions (filled areas)
    for region in data.get('regions', []):
        if len(region) > 2:
            create_region(bm, region, z_offset, thickness)
    
    bm.to_mesh(mesh)
    bm.free()
    
    # Clean up mesh - remove doubles to merge vertices
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.remove_doubles(threshold=0.001)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode='OBJECT')
    obj.select_set(False)
    
    # Add material
    mat = bpy.data.materials.new(name=f"{name}_mat")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get('Principled BSDF')
    if bsdf:
        bsdf.inputs['Base Color'].default_value = color
        bsdf.inputs['Metallic'].default_value = 1.0 if 'copper' in name.lower() else 0.0
        bsdf.inputs['Roughness'].default_value = 0.2 if 'copper' in name.lower() else 0.5
    
    obj.data.materials.append(mat)
    return obj

def create_trace(bm, start, end, width, z, thickness):
    """Create a rectangular trace between two points"""
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = (dx**2 + dy**2)**0.5
    
    if length < 0.001:
        return
    
    # Perpendicular direction
    px = -dy / length * width / 2
    py = dx / length * width / 2
    
    # Create 8 vertices (4 top, 4 bottom)
    verts = [
        bm.verts.new((start[0] + px, start[1] + py, z)),
        bm.verts.new((start[0] - px, start[1] - py, z)),
        bm.verts.new((end[0] - px, end[1] - py, z)),
        bm.verts.new((end[0] + px, end[1] + py, z)),
        bm.verts.new((start[0] + px, start[1] + py, z + thickness)),
        bm.verts.new((start[0] - px, start[1] - py, z + thickness)),
        bm.verts.new((end[0] - px, end[1] - py, z + thickness)),
        bm.verts.new((end[0] + px, end[1] + py, z + thickness)),
    ]
    
    # Create faces
    bm.faces.new([verts[0], verts[1], verts[2], verts[3]])  # Bottom
    bm.faces.new([verts[4], verts[7], verts[6], verts[5]])  # Top
    bm.faces.new([verts[0], verts[4], verts[5], verts[1]])  # Side
    bm.faces.new([verts[1], verts[5], verts[6], verts[2]])  # Side
    bm.faces.new([verts[2], verts[6], verts[7], verts[3]])  # Side
    bm.faces.new([verts[3], verts[7], verts[4], verts[0]])  # Side
    
    return verts

def create_circular_pad(bm, pos, diameter, z, thickness, segments=16):
    """Create a circular pad"""
    radius = diameter / 2
    import math
    
    bottom_verts = []
    top_verts = []
    
    for i in range(segments):
        angle = (i / segments) * 2 * math.pi
        x = pos[0] + radius * math.cos(angle)
        y = pos[1] + radius * math.sin(angle)
        bottom_verts.append(bm.verts.new((x, y, z)))
        top_verts.append(bm.verts.new((x, y, z + thickness)))
    
    # Create faces
    bm.faces.new(bottom_verts)
    bm.faces.new(list(reversed(top_verts)))
    
    for i in range(segments):
        next_i = (i + 1) % segments
        bm.faces.new([bottom_verts[i], bottom_verts[next_i], 
                     top_verts[next_i], top_verts[i]])

def create_rectangular_pad(bm, pos, width, height, z, thickness):
    """Create a rectangular pad"""
    hw = width / 2
    hh = height / 2
    
    verts = [
        bm.verts.new((pos[0] - hw, pos[1] - hh, z)),
        bm.verts.new((pos[0] + hw, pos[1] - hh, z)),
        bm.verts.new((pos[0] + hw, pos[1] + hh, z)),
        bm.verts.new((pos[0] - hw, pos[1] + hh, z)),
        bm.verts.new((pos[0] - hw, pos[1] - hh, z + thickness)),
        bm.verts.new((pos[0] + hw, pos[1] - hh, z + thickness)),
        bm.verts.new((pos[0] + hw, pos[1] + hh, z + thickness)),
        bm.verts.new((pos[0] - hw, pos[1] + hh, z + thickness)),
    ]
    
    bm.faces.new([verts[0], verts[1], verts[2], verts[3]])
    bm.faces.new([verts[4], verts[7], verts[6], verts[5]])
    bm.faces.new([verts[0], verts[4], verts[5], verts[1]])
    bm.faces.new([verts[1], verts[5], verts[6], verts[2]])
    bm.faces.new([verts[2], verts[6], verts[7], verts[3]])
    bm.faces.new([verts[3], verts[7], verts[4], verts[0]])

def create_region(bm, points, z, thickness):
    """Create a filled region (polygon)"""
    if len(points) < 3:
        return
    
    bottom_verts = [bm.verts.new((p[0], p[1], z)) for p in points]
    top_verts = [bm.verts.new((p[0], p[1], z + thickness)) for p in points]
    
    bm.faces.new(bottom_verts)
    bm.faces.new(list(reversed(top_verts)))
    
    for i in range(len(points)):
        next_i = (i + 1) % len(points)
        bm.faces.new([bottom_verts[i], bottom_verts[next_i], 
                     top_verts[next_i], top_verts[i]])

def create_drill_holes(holes, board_thickness, z_offset):
    """Create drill holes"""
    if not holes:
        return None
    
    mesh = bpy.data.meshes.new("Drill_Holes")
    obj = bpy.data.objects.new("Drill_Holes", mesh)
    bpy.context.collection.objects.link(obj)
    
    bm = bmesh.new()
    
    import math
    for hole in holes:
        radius = hole['diameter'] / 2
        segments = 16
        
        bottom_verts = []
        top_verts = []
        
        for i in range(segments):
            angle = (i / segments) * 2 * math.pi
            x = hole['pos'][0] + radius * math.cos(angle)
            y = hole['pos'][1] + radius * math.sin(angle)
            bottom_verts.append(bm.verts.new((x, y, z_offset)))
            top_verts.append(bm.verts.new((x, y, z_offset + board_thickness)))
        
        bm.faces.new(bottom_verts)
        bm.faces.new(list(reversed(top_verts)))
        
        for i in range(segments):
            next_i = (i + 1) % segments
            bm.faces.new([bottom_verts[i], bottom_verts[next_i], 
                         top_verts[next_i], top_verts[i]])
    
    bm.to_mesh(mesh)
    bm.free()
    
    # Material
    mat = bpy.data.materials.new(name="Drill_mat")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get('Principled BSDF')
    if bsdf:
        bsdf.inputs['Base Color'].default_value = (0.05, 0.05, 0.05, 1.0)
        bsdf.inputs['Metallic'].default_value = 0.8
    
    obj.data.materials.append(mat)
    return obj

# Operator
class ImportGerber(bpy.types.Operator, ImportHelper):
    bl_idname = "import_pcb.gerber"
    bl_label = "Import Gerber PCB"
    bl_options = {'REGISTER', 'UNDO'}
    
    filename_ext = ".zip"
    filter_glob: StringProperty(default="*.zip;*.gbr;*.gtl;*.gbl;*.gts;*.gbs;*.gto;*.gbo;*.drl", options={'HIDDEN'})
    filepath: StringProperty(subtype='FILE_PATH')
    directory: StringProperty(subtype='DIR_PATH')
    files: CollectionProperty(type=bpy.types.OperatorFileListElement)
    
    copper_thickness: FloatProperty(name="Copper Thickness", default=0.035, min=0.001, max=1.0, unit='LENGTH')
    board_thickness: FloatProperty(name="Board Thickness", default=1.6, min=0.1, max=10.0, unit='LENGTH')
    soldermask_thickness: FloatProperty(name="Soldermask Thickness", default=0.025, min=0.001, max=0.5, unit='LENGTH')
    silkscreen_thickness: FloatProperty(name="Silkscreen Thickness", default=0.020, min=0.001, max=0.5, unit='LENGTH')
    
    import_top_copper: BoolProperty(name="Import Top Copper", default=True)
    import_bottom_copper: BoolProperty(name="Import Bottom Copper", default=True)
    import_top_soldermask: BoolProperty(name="Import Top Soldermask", default=True)
    import_bottom_soldermask: BoolProperty(name="Import Bottom Soldermask", default=True)
    import_top_silkscreen: BoolProperty(name="Import Top Silkscreen", default=True)
    import_bottom_silkscreen: BoolProperty(name="Import Bottom Silkscreen", default=True)
    import_drills: BoolProperty(name="Import Drill Holes", default=True)
    
    def draw(self, context):
        layout = self.layout
        
        box = layout.box()
        box.label(text="Layer Thickness:")
        box.prop(self, "board_thickness")
        box.prop(self, "copper_thickness")
        box.prop(self, "soldermask_thickness")
        box.prop(self, "silkscreen_thickness")
        
        box = layout.box()
        box.label(text="Layers to Import:")
        box.prop(self, "import_top_copper")
        box.prop(self, "import_bottom_copper")
        box.prop(self, "import_top_soldermask")
        box.prop(self, "import_bottom_soldermask")
        box.prop(self, "import_top_silkscreen")
        box.prop(self, "import_bottom_silkscreen")
        box.prop(self, "import_drills")
    
    def execute(self, context):
        temp_dir = None
        files_to_process = []
        
        try:
            # Check if it's a ZIP file
            if self.filepath.lower().endswith('.zip'):
                # Extract ZIP to temporary directory
                temp_dir = tempfile.mkdtemp()
                with zipfile.ZipFile(self.filepath, 'r') as zip_ref:
                    zip_ref.extractall(temp_dir)
                
                # Find all Gerber files in extracted content
                for root, dirs, files in os.walk(temp_dir):
                    for file in files:
                        ext = file.split('.')[-1].lower()
                        if ext in ['gbr', 'gtl', 'gbl', 'gts', 'gbs', 'gto', 'gbo', 'drl', 'txt'] or 'drill' in file.lower():
                            files_to_process.append({
                                'path': os.path.join(root, file),
                                'name': file
                            })
            else:
                # Process individual files or directory
                if self.files:
                    for file_elem in self.files:
                        filepath = os.path.join(self.directory, file_elem.name)
                        files_to_process.append({
                            'path': filepath,
                            'name': file_elem.name
                        })
                else:
                    # Single file selected
                    files_to_process.append({
                        'path': self.filepath,
                        'name': os.path.basename(self.filepath)
                    })
            
            if not files_to_process:
                self.report({'ERROR'}, "No Gerber files found")
                return {'CANCELLED'}
            
            # Layer mapping (common file extensions and patterns)
            layer_map = {
                'gtl': ('top_copper', (0.8, 0.5, 0.2, 1.0)),
                'gbl': ('bottom_copper', (0.8, 0.5, 0.2, 1.0)),
                'gts': ('top_soldermask', (0.0, 0.3, 0.0, 0.8)),
                'gbs': ('bottom_soldermask', (0.0, 0.3, 0.0, 0.8)),
                'gto': ('top_silkscreen', (1.0, 1.0, 1.0, 1.0)),
                'gbo': ('bottom_silkscreen', (1.0, 1.0, 1.0, 1.0)),
            }
            
            # Additional pattern matching for non-standard names
            pattern_map = {
                'top': 'top_copper',
                'bottom': 'bottom_copper',
                'front': 'top_copper',
                'back': 'bottom_copper',
                'copper': 'top_copper',
                'cu': 'copper',
                'mask': 'soldermask',
                'silk': 'silkscreen',
            }
            
            layers = {}
            drill_file = None
            
            # Parse all files
            for file_info in files_to_process:
                filepath = file_info['path']
                filename = file_info['name'].lower()
                ext = filename.split('.')[-1].lower()
                
                print(f"Processing: {filename}")
                
                # Check for drill files
                if ext == 'drl' or 'drill' in filename or ext == 'txt' and 'drill' in filename or ext == 'xln':
                    drill_file = filepath
                    print(f"  -> Identified as drill file")
                    continue
                
                # Skip outline files
                if 'outline' in filename or 'edge' in filename or ext in ['gm1', 'gko']:
                    print(f"  -> Skipping outline file")
                    continue
                
                # Try to identify layer by extension
                layer_name = None
                color = None
                
                if ext in layer_map:
                    layer_name, color = layer_map[ext]
                    print(f"  -> Identified as {layer_name} by extension")
                else:
                    # Try pattern matching in filename
                    filename_lower = filename.replace('-', '_').replace(' ', '_')
                    
                    # Check for copper layers
                    if any(term in filename_lower for term in ['copper', 'cu', '.gtl', '.gbl', '.cmp', '.sol']):
                        if any(term in filename_lower for term in ['top', 'front', 'f_cu', 'f.cu', 'gtl', 'cmp', 'l1']):
                            layer_name = 'top_copper'
                            color = (0.8, 0.5, 0.2, 1.0)
                        elif any(term in filename_lower for term in ['bottom', 'back', 'b_cu', 'b.cu', 'gbl', 'sol', 'l2']):
                            layer_name = 'bottom_copper'
                            color = (0.8, 0.5, 0.2, 1.0)
                    
                    # Check for soldermask
                    elif any(term in filename_lower for term in ['mask', 'gts', 'gbs', 'stc', 'sts']):
                        if any(term in filename_lower for term in ['top', 'front', 'f_mask', 'f.mask', 'gts']):
                            layer_name = 'top_soldermask'
                            color = (0.0, 0.3, 0.0, 0.8)
                        elif any(term in filename_lower for term in ['bottom', 'back', 'b_mask', 'b.mask', 'gbs']):
                            layer_name = 'bottom_soldermask'
                            color = (0.0, 0.3, 0.0, 0.8)
                    
                    # Check for silkscreen
                    elif any(term in filename_lower for term in ['silk', 'legend', 'gto', 'gbo', 'plc', 'pls']):
                        if any(term in filename_lower for term in ['top', 'front', 'f_silk', 'f.silk', 'gto']):
                            layer_name = 'top_silkscreen'
                            color = (1.0, 1.0, 1.0, 1.0)
                        elif any(term in filename_lower for term in ['bottom', 'back', 'b_silk', 'b.silk', 'gbo']):
                            layer_name = 'bottom_silkscreen'
                            color = (1.0, 1.0, 1.0, 1.0)
                    
                    if layer_name:
                        print(f"  -> Identified as {layer_name} by pattern matching")
                
                if layer_name and color:
                    try:
                        parser = GerberParser()
                        data = parser.parse_file(filepath)
                        
                        # Check if we got any data
                        has_data = (data['paths'] or data['flashes'] or data['regions'])
                        
                        if has_data:
                            layers[layer_name] = {'data': data, 'color': color}
                            print(f"  -> Successfully parsed: {len(data['paths'])} paths, {len(data['flashes'])} flashes, {len(data['regions'])} regions")
                        else:
                            print(f"  -> File parsed but contains no geometry")
                    except Exception as e:
                        print(f"  -> Error parsing: {str(e)}")
            
            if not layers and not drill_file:
                self.report({'ERROR'}, "No valid Gerber or drill files found")
                return {'CANCELLED'}
            
            print(f"\nTotal layers parsed: {len(layers)}")
            if drill_file:
                print(f"Drill file found: {os.path.basename(drill_file)}")
            
            # Create collection for PCB
            pcb_collection = bpy.data.collections.new("PCB_Import")
            bpy.context.scene.collection.children.link(pcb_collection)
            
            # Layer Z positions (fixed for proper stackup)
            z_positions = {
                'bottom_silkscreen': 0.0,
                'bottom_soldermask': self.silkscreen_thickness,
                'bottom_copper': self.silkscreen_thickness + self.soldermask_thickness,
                'top_copper': self.silkscreen_thickness + self.soldermask_thickness + self.board_thickness,
                'top_soldermask': self.silkscreen_thickness + self.soldermask_thickness + self.board_thickness + self.copper_thickness,
                'top_silkscreen': self.silkscreen_thickness + self.soldermask_thickness + self.board_thickness + self.copper_thickness + self.soldermask_thickness,
            }
            
            layer_thickness = {
                'bottom_copper': self.copper_thickness,
                'top_copper': self.copper_thickness,
                'bottom_soldermask': self.soldermask_thickness,
                'top_soldermask': self.soldermask_thickness,
                'bottom_silkscreen': self.silkscreen_thickness,
                'top_silkscreen': self.silkscreen_thickness,
            }
            
            # Create layers
            import_flags = {
                'top_copper': self.import_top_copper,
                'bottom_copper': self.import_bottom_copper,
                'top_soldermask': self.import_top_soldermask,
                'bottom_soldermask': self.import_bottom_soldermask,
                'top_silkscreen': self.import_top_silkscreen,
                'bottom_silkscreen': self.import_bottom_silkscreen,
            }
            
            created_layers = 0
            for layer_name, layer_info in layers.items():
                if import_flags.get(layer_name, False):
                    print(f"Creating layer: {layer_name}")
                    obj = create_pcb_layer(
                        layer_name.replace('_', ' ').title(),
                        layer_info['data'],
                        layer_info['color'],
                        layer_thickness[layer_name],
                        z_positions[layer_name]
                    )
                    pcb_collection.objects.link(obj)
                    bpy.context.collection.objects.unlink(obj)
                    created_layers += 1
            
            # Create drill holes
            if drill_file and self.import_drills:
                try:
                    print("Creating drill holes...")
                    drill_parser = DrillParser()
                    holes = drill_parser.parse_file(drill_file)
                    if holes:
                        print(f"  -> Found {len(holes)} holes")
                        obj = create_drill_holes(holes, self.board_thickness + 2 * self.copper_thickness, 0.0)
                        if obj:
                            pcb_collection.objects.link(obj)
                            bpy.context.collection.objects.unlink(obj)
                    else:
                        print("  -> No holes found in drill file")
                except Exception as e:
                    print(f"  -> Error processing drill file: {str(e)}")
            
            # Calculate board bounds from all layers to center at origin
            min_x, max_x = float('inf'), float('-inf')
            min_y, max_y = float('inf'), float('-inf')
            
            for layer_info in layers.values():
                for path in layer_info['data'].get('paths', []):
                    for point in [path['start'], path['end']]:
                        min_x = min(min_x, point[0])
                        max_x = max(max_x, point[0])
                        min_y = min(min_y, point[1])
                        max_y = max(max_y, point[1])
                
                for flash in layer_info['data'].get('flashes', []):
                    point = flash['pos']
                    min_x = min(min_x, point[0])
                    max_x = max(max_x, point[0])
                    min_y = min(min_y, point[1])
                    max_y = max(max_y, point[1])
            
            # Calculate center offset to move everything to origin
            if min_x != float('inf'):
                center_x = (min_x + max_x) / 2
                center_y = (min_y + max_y) / 2
                width = max_x - min_x + 5  # Add margin
                height = max_y - min_y + 5
                
                # Move all imported objects to center at origin
                for obj in pcb_collection.objects:
                    obj.location.x -= center_x
                    obj.location.y -= center_y
                
                # Create substrate at origin
                bpy.ops.mesh.primitive_cube_add(location=(0, 0, self.silkscreen_thickness + self.soldermask_thickness + (self.board_thickness / 2)))
                substrate = bpy.context.active_object
                substrate.name = "PCB_Substrate"
                substrate.scale = (width / 2, height / 2, self.board_thickness / 2)
            else:
                # Fallback if no geometry found
                bpy.ops.mesh.primitive_cube_add(location=(0, 0, self.silkscreen_thickness + self.soldermask_thickness + (self.board_thickness / 2)))
                substrate = bpy.context.active_object
                substrate.name = "PCB_Substrate"
                substrate.scale = (25, 25, self.board_thickness / 2)
            
            # Create substrate (FR4 board)
            
            
            # Create drill holes (after centering calculation)
            if drill_file and self.import_drills:
                try:
                    print("Creating drill holes...")
                    drill_parser = DrillParser()
                    holes = drill_parser.parse_file(drill_file)
                    if holes:
                        print(f"  -> Found {len(holes)} holes")
                        obj = create_drill_holes(holes, self.board_thickness + 2 * self.copper_thickness, 0.0)
                        if obj:
                            pcb_collection.objects.link(obj)
                            bpy.context.collection.objects.unlink(obj)
                            # Center drill holes too
                            if min_x != float('inf'):
                                obj.location.x -= center_x
                                obj.location.y -= center_y
                    else:
                        print("  -> No holes found in drill file")
                except Exception as e:
                    print(f"  -> Error processing drill file: {str(e)}")
            
            # Create substrate (FR4 board)
            
            # FR4 material
            mat = bpy.data.materials.new(name="FR4")
            mat.use_nodes = True
            bsdf = mat.node_tree.nodes.get('Principled BSDF')
            if bsdf:
                bsdf.inputs['Base Color'].default_value = (0.2, 0.25, 0.15, 1.0)
                bsdf.inputs['Roughness'].default_value = 0.4
            
            substrate.data.materials.append(mat)
            pcb_collection.objects.link(substrate)
            bpy.context.collection.objects.unlink(substrate)
            
            self.report({'INFO'}, f"Imported {created_layers} layers successfully")
            
            # Print summary for debugging
            print("\n" + "="*60)
            print("IMPORT SUMMARY")
            print("="*60)
            print(f"Layers found: {list(layers.keys())}")
            print(f"Layers created: {created_layers}")
            print(f"Drill file: {'Yes' if drill_file else 'No'}")
            print("="*60 + "\n")
            
            return {'FINISHED'}
            
        except Exception as e:
            self.report({'ERROR'}, f"Import failed: {str(e)}")
            import traceback
            traceback.print_exc()
            return {'CANCELLED'}
            
        finally:
            # Clean up temporary directory
            if temp_dir and os.path.exists(temp_dir):
                shutil.rmtree(temp_dir)

# PCB Utilities Panel
class PCB_PT_UtilitiesPanel(bpy.types.Panel):
    bl_label = "PCB Utilities"
    bl_idname = "PCB_PT_utilities"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'PCB Tools'
    
    def draw(self, context):
        layout = self.layout
        scene = context.scene
        
        box = layout.box()
        box.label(text="Material Assignment", icon='MATERIAL')
        
        col = box.column(align=True)
        col.prop_search(scene, "pcb_top_copper_mat", bpy.data, "materials", text="Top Copper")
        col.prop_search(scene, "pcb_bottom_copper_mat", bpy.data, "materials", text="Bottom Copper")
        col.prop_search(scene, "pcb_top_mask_mat", bpy.data, "materials", text="Top Mask")
        col.prop_search(scene, "pcb_bottom_mask_mat", bpy.data, "materials", text="Bottom Mask")
        col.prop_search(scene, "pcb_top_silk_mat", bpy.data, "materials", text="Top Silk")
        col.prop_search(scene, "pcb_bottom_silk_mat", bpy.data, "materials", text="Bottom Silk")
        col.prop_search(scene, "pcb_substrate_mat", bpy.data, "materials", text="Substrate")
        
        col = box.column(align=True)
        col.operator("pcb.assign_materials", icon='CHECKMARK')
        col.operator("pcb.merge_layers", icon='MOD_BOOLEAN')
        
        box = layout.box()
        box.label(text="Geometry Operations", icon='MESH_DATA')
        col = box.column(align=True)
        col.operator("pcb.smooth_layers", icon='MOD_SMOOTH')
        col.operator("pcb.overlay_on_stl", icon='OVERLAY')
        col.operator("pcb.center_at_origin", icon='OBJECT_ORIGIN')
        
        box = layout.box()
        box.label(text="Quality Enhancement", icon='SHADING_RENDERED')
        col = box.column(align=True)
        col.prop(scene, "pcb_subdivision_level", text="Subdivision")
        col.operator("pcb.enhance_quality", icon='MODIFIER')

# Operator: Assign Materials
class PCB_OT_AssignMaterials(bpy.types.Operator):
    bl_idname = "pcb.assign_materials"
    bl_label = "Assign Materials to Layers"
    bl_description = "Assign your existing materials to imported Gerber layers"
    bl_options = {'REGISTER', 'UNDO'}
    
    def execute(self, context):
        scene = context.scene
        
        material_map = {
            'Top Copper': scene.pcb_top_copper_mat,
            'Bottom Copper': scene.pcb_bottom_copper_mat,
            'Top Soldermask': scene.pcb_top_mask_mat,
            'Bottom Soldermask': scene.pcb_bottom_mask_mat,
            'Top Silkscreen': scene.pcb_top_silk_mat,
            'Bottom Silkscreen': scene.pcb_bottom_silk_mat,
            'PCB_Substrate': scene.pcb_substrate_mat,
        }
        
        assigned = 0
        for obj in bpy.data.objects:
            if obj.type == 'MESH':
                for layer_name, mat_name in material_map.items():
                    if layer_name in obj.name and mat_name:
                        mat = bpy.data.materials.get(mat_name)
                        if mat:
                            # Clear existing materials
                            obj.data.materials.clear()
                            # Assign new material
                            obj.data.materials.append(mat)
                            assigned += 1
                            print(f"Assigned '{mat_name}' to '{obj.name}'")
        
        self.report({'INFO'}, f"Assigned materials to {assigned} objects")
        return {'FINISHED'}

# Operator: Merge Layers
class PCB_OT_MergeLayers(bpy.types.Operator):
    bl_idname = "pcb.merge_layers"
    bl_label = "Merge Similar Layers"
    bl_description = "Merge imported layers with existing PCB geometry"
    bl_options = {'REGISTER', 'UNDO'}
    
    def execute(self, context):
        # Group objects by layer type
        layer_groups = {}
        
        for obj in bpy.data.objects:
            if obj.type == 'MESH':
                for layer_type in ['Top Copper', 'Bottom Copper', 'Top Soldermask', 
                                  'Bottom Soldermask', 'Top Silkscreen', 'Bottom Silkscreen']:
                    if layer_type in obj.name:
                        if layer_type not in layer_groups:
                            layer_groups[layer_type] = []
                        layer_groups[layer_type].append(obj)
        
        merged = 0
        for layer_type, objects in layer_groups.items():
            if len(objects) > 1:
                # Select objects to merge
                bpy.ops.object.select_all(action='DESELECT')
                for obj in objects:
                    obj.select_set(True)
                context.view_layer.objects.active = objects[0]
                
                # Join objects
                bpy.ops.object.join()
                merged += len(objects) - 1
                print(f"Merged {len(objects)} objects for {layer_type}")
        
        self.report({'INFO'}, f"Merged {merged} objects")
        return {'FINISHED'}

# Operator: Smooth Layers
class PCB_OT_SmoothLayers(bpy.types.Operator):
    bl_idname = "pcb.smooth_layers"
    bl_label = "Smooth Sharp Edges"
    bl_description = "Apply smooth shading and edge split for sharp looking PCB"
    bl_options = {'REGISTER', 'UNDO'}
    
    def execute(self, context):
        smoothed = 0
        
        for obj in context.selected_objects:
            if obj.type == 'MESH':
                # Apply smooth shading
                bpy.context.view_layer.objects.active = obj
                bpy.ops.object.shade_smooth()
                
                # Add edge split modifier for sharp edges
                if not any(mod.type == 'EDGE_SPLIT' for mod in obj.modifiers):
                    modifier = obj.modifiers.new(name="EdgeSplit", type='EDGE_SPLIT')
                    modifier.split_angle = 0.523599  # 30 degrees
                    modifier.use_edge_angle = True
                
                # Enable auto smooth
                obj.data.use_auto_smooth = True
                obj.data.auto_smooth_angle = 0.523599
                
                smoothed += 1
        
        self.report({'INFO'}, f"Smoothed {smoothed} objects")
        return {'FINISHED'}

# Operator: Align to Existing
class PCB_OT_AlignToExisting(bpy.types.Operator):
    bl_idname = "pcb.align_to_existing"
    bl_label = "Align Imported to Existing"
    bl_description = "Align imported Gerber geometry to existing PCB model"
    bl_options = {'REGISTER', 'UNDO'}
    
    def execute(self, context):
        # Find PCB_Import collection
        pcb_collection = bpy.data.collections.get("PCB_Import")
        if not pcb_collection:
            self.report({'ERROR'}, "No PCB_Import collection found")
            return {'CANCELLED'}
        
        # Find existing substrate or reference object
        substrate = None
        for obj in context.scene.objects:
            if 'substrate' in obj.name.lower() or 'pcb' in obj.name.lower() or 'board' in obj.name.lower():
                if obj not in pcb_collection.objects.values():
                    substrate = obj
                    break
        
        if not substrate:
            self.report({'WARNING'}, "No existing PCB reference found. Select your existing PCB first.")
            return {'CANCELLED'}
        
        # Get substrate bounds
        substrate_loc = substrate.location.copy()
        
        # Move entire PCB_Import collection to align
        for obj in pcb_collection.objects:
            obj.location = substrate_loc
        
        self.report({'INFO'}, "Aligned imported PCB to existing geometry")
        return {'FINISHED'}

# Operator: Enhance Quality
class PCB_OT_EnhanceQuality(bpy.types.Operator):
    bl_idname = "pcb.enhance_quality"
    bl_label = "Enhance Visual Quality"
    bl_description = "Apply subdivision and smooth shading for high-quality render"
    bl_options = {'REGISTER', 'UNDO'}
    
    def execute(self, context):
        scene = context.scene
        enhanced = 0
        
        for obj in context.selected_objects:
            if obj.type == 'MESH':
                # Add subdivision surface
                if not any(mod.type == 'SUBSURF' for mod in obj.modifiers):
                    modifier = obj.modifiers.new(name="Subdivision", type='SUBSURF')
                    modifier.levels = scene.pcb_subdivision_level
                    modifier.render_levels = scene.pcb_subdivision_level + 1
                
                # Smooth shading
                bpy.context.view_layer.objects.active = obj
                bpy.ops.object.shade_smooth()
                
                # Auto smooth
                obj.data.use_auto_smooth = True
                obj.data.auto_smooth_angle = 0.610865  # 35 degrees
                
                enhanced += 1
        
        self.report({'INFO'}, f"Enhanced {enhanced} objects")
        return {'FINISHED'}

# Operator: Center at Origin
class PCB_OT_CenterAtOrigin(bpy.types.Operator):
    bl_idname = "pcb.center_at_origin"
    bl_label = "Center PCB at Origin"
    bl_description = "Move PCB_Import collection to center at world origin"
    bl_options = {'REGISTER', 'UNDO'}
    
    def execute(self, context):
        pcb_collection = bpy.data.collections.get("PCB_Import")
        if not pcb_collection:
            self.report({'ERROR'}, "No PCB_Import collection found")
            return {'CANCELLED'}
        
        # Calculate bounds of all objects
        min_x, max_x = float('inf'), float('-inf')
        min_y, max_y = float('inf'), float('-inf')
        
        for obj in pcb_collection.objects:
            if obj.type == 'MESH' and len(obj.data.vertices) > 0:
                for v in obj.data.vertices:
                    world_co = obj.matrix_world @ v.co
                    min_x = min(min_x, world_co.x)
                    max_x = max(max_x, world_co.x)
                    min_y = min(min_y, world_co.y)
                    max_y = max(max_y, world_co.y)
        
        if min_x == float('inf'):
            self.report({'ERROR'}, "No geometry found")
            return {'CANCELLED'}
        
        # Calculate offset
        center_x = (min_x + max_x) / 2
        center_y = (min_y + max_y) / 2
        
        # Move all objects
        for obj in pcb_collection.objects:
            obj.location.x -= center_x
            obj.location.y -= center_y
        
        self.report({'INFO'}, f"Centered PCB at origin (offset: {-center_x:.2f}, {-center_y:.2f})")
        return {'FINISHED'}

# Operator: Overlay on STL
class PCB_OT_OverlayOnSTL(bpy.types.Operator):
    bl_idname = "pcb.overlay_on_stl"
    bl_label = "Overlay Copper on STL"
    bl_description = "Position imported copper traces on your KiCad STL export"
    bl_options = {'REGISTER', 'UNDO'}
    
    copper_z_offset: bpy.props.FloatProperty(
        name="Z Offset",
        default=0.0,
        min=-5.0,
        max=5.0,
        description="Additional Z offset for fine-tuning"
    )
    
    scale_match: bpy.props.BoolProperty(
        name="Match Scale",
        default=True,
        description="Auto-scale Gerber to match STL dimensions"
    )
    
    def execute(self, context):
        # Find the STL PCB (look for object with "pcb" or similar in name)
        stl_pcb = None
        
        # First, try to find by selection
        if context.selected_objects:
            for obj in context.selected_objects:
                if obj.type == 'MESH':
                    # Check if it's NOT from PCB_Import collection
                    pcb_import_col = bpy.data.collections.get("PCB_Import")
                    if not pcb_import_col or obj.name not in pcb_import_col.objects:
                        stl_pcb = obj
                        break
        
        # If not found by selection, find largest mesh object outside PCB_Import
        if not stl_pcb:
            max_volume = 0
            pcb_import_col = bpy.data.collections.get("PCB_Import")
            
            for obj in context.scene.objects:
                if obj.type == 'MESH':
                    # Skip if in PCB_Import collection
                    if pcb_import_col and obj.name in pcb_import_col.objects:
                        continue
                    
                    # Calculate volume
                    dims = obj.dimensions
                    volume = dims.x * dims.y * dims.z
                    
                    # Look for board-like proportions (thin and wide)
                    if dims.x > 0 and dims.y > 0 and dims.z > 0:
                        aspect_ratio = max(dims.x, dims.y) / dims.z
                        if aspect_ratio > 5 and volume > max_volume:  # Board is typically thin
                            max_volume = volume
                            stl_pcb = obj
        
        if not stl_pcb:
            self.report({'ERROR'}, "No STL PCB found. Select your KiCad STL board first, then run this operator.")
            return {'CANCELLED'}
        
        print(f"Found STL PCB: {stl_pcb.name}")
        
        # Get STL PCB bounds in world space
        stl_matrix = stl_pcb.matrix_world
        stl_bbox = [stl_matrix @ Vector(corner) for corner in stl_pcb.bound_box]
        
        stl_min_x = min(v.x for v in stl_bbox)
        stl_max_x = max(v.x for v in stl_bbox)
        stl_min_y = min(v.y for v in stl_bbox)
        stl_max_y = max(v.y for v in stl_bbox)
        stl_min_z = min(v.z for v in stl_bbox)
        stl_max_z = max(v.z for v in stl_bbox)
        
        stl_center_x = (stl_min_x + stl_max_x) / 2
        stl_center_y = (stl_min_y + stl_max_y) / 2
        stl_width = stl_max_x - stl_min_x
        stl_height = stl_max_y - stl_min_y
        board_thickness = stl_max_z - stl_min_z
        
        print(f"STL bounds: X({stl_min_x:.2f}, {stl_max_x:.2f}) Y({stl_min_y:.2f}, {stl_max_y:.2f}) Z({stl_min_z:.2f}, {stl_max_z:.2f})")
        print(f"Board thickness: {board_thickness:.4f}")
        
        # Find PCB_Import collection
        pcb_collection = bpy.data.collections.get("PCB_Import")
        if not pcb_collection:
            self.report({'ERROR'}, "Import Gerber files first")
            return {'CANCELLED'}
        
        # Calculate Gerber bounds
        gerber_objects = list(pcb_collection.objects)
        if not gerber_objects:
            self.report({'ERROR'}, "No objects in PCB_Import collection")
            return {'CANCELLED'}
        
        # Get bounds of all Gerber objects combined
        all_verts = []
        for obj in gerber_objects:
            if obj.type == 'MESH':
                for v in obj.data.vertices:
                    world_co = obj.matrix_world @ v.co
                    all_verts.append(world_co)
        
        if not all_verts:
            self.report({'ERROR'}, "No geometry found in imported Gerber")
            return {'CANCELLED'}
        
        gerber_min_x = min(v.x for v in all_verts)
        gerber_max_x = max(v.x for v in all_verts)
        gerber_min_y = min(v.y for v in all_verts)
        gerber_max_y = max(v.y for v in all_verts)
        
        gerber_center_x = (gerber_min_x + gerber_max_x) / 2
        gerber_center_y = (gerber_min_y + gerber_max_y) / 2
        gerber_width = gerber_max_x - gerber_min_x
        gerber_height = gerber_max_y - gerber_min_y
        
        print(f"Gerber bounds: X({gerber_min_x:.2f}, {gerber_max_x:.2f}) Y({gerber_min_y:.2f}, {gerber_max_y:.2f})")
        
        # Calculate scale factor if enabled
        scale_factor = 1.0
        if self.scale_match and gerber_width > 0 and gerber_height > 0:
            scale_x = stl_width / gerber_width
            scale_y = stl_height / gerber_height
            scale_factor = (scale_x + scale_y) / 2  # Average scale
            print(f"Scale factor: {scale_factor:.4f}")
        
        # Calculate XY offsets
        offset_x = stl_center_x - (gerber_center_x * scale_factor)
        offset_y = stl_center_y - (gerber_center_y * scale_factor)
        
        # Define layer Z-positions relative to STL board
        # Typical stackup from bottom to top:
        copper_thickness = 0.035
        soldermask_thickness = 0.025
        silkscreen_thickness = 0.020
        
        layer_z_positions = {
            # Bottom layers (below board)
            'bottom_silkscreen': stl_min_z - silkscreen_thickness - soldermask_thickness - copper_thickness + self.copper_z_offset,
            'bottom_soldermask': stl_min_z - soldermask_thickness - copper_thickness + self.copper_z_offset,
            'bottom_copper': stl_min_z - copper_thickness + self.copper_z_offset,
            # Top layers (on top of board)
            'top_copper': stl_max_z + self.copper_z_offset,
            'top_soldermask': stl_max_z + copper_thickness + self.copper_z_offset,
            'top_silkscreen': stl_max_z + copper_thickness + soldermask_thickness + self.copper_z_offset,
        }
        
        print(f"Layer Z positions:")
        for layer, z in layer_z_positions.items():
            print(f"  {layer}: {z:.4f}")
        
        # Position each Gerber object
        for obj in gerber_objects:
            # Apply scale
            if self.scale_match:
                obj.scale = (scale_factor, scale_factor, 1.0)
            
            # Determine layer type from object name
            obj_name_lower = obj.name.lower()
            layer_z = None
            
            # Get current Z position of the object (to understand its original offset)
            current_z = obj.location.z
            
            # Match layer type and calculate NEW absolute Z position
            if 'top' in obj_name_lower:
                if 'copper' in obj_name_lower:
                    layer_z = layer_z_positions['top_copper']
                    print(f"Positioning {obj.name} at Z={layer_z:.4f} (was {current_z:.4f}) (top copper)")
                elif 'soldermask' in obj_name_lower or 'mask' in obj_name_lower:
                    layer_z = layer_z_positions['top_soldermask']
                    print(f"Positioning {obj.name} at Z={layer_z:.4f} (was {current_z:.4f}) (top soldermask)")
                elif 'silkscreen' in obj_name_lower or 'silk' in obj_name_lower:
                    layer_z = layer_z_positions['top_silkscreen']
                    print(f"Positioning {obj.name} at Z={layer_z:.4f} (was {current_z:.4f}) (top silkscreen)")
            elif 'bottom' in obj_name_lower:
                if 'copper' in obj_name_lower:
                    layer_z = layer_z_positions['bottom_copper']
                    print(f"Positioning {obj.name} at Z={layer_z:.4f} (was {current_z:.4f}) (bottom copper)")
                elif 'soldermask' in obj_name_lower or 'mask' in obj_name_lower:
                    layer_z = layer_z_positions['bottom_soldermask']
                    print(f"Positioning {obj.name} at Z={layer_z:.4f} (was {current_z:.4f}) (bottom soldermask)")
                elif 'silkscreen' in obj_name_lower or 'silk' in obj_name_lower:
                    layer_z = layer_z_positions['bottom_silkscreen']
                    print(f"Positioning {obj.name} at Z={layer_z:.4f} (was {current_z:.4f}) (bottom silkscreen)")
            
            # Apply position - set ABSOLUTE world position
            if layer_z is not None:
                # We need to offset vertices, not just object location
                # because the geometry already has Z-coordinates baked in
                
                # Calculate how much to move the geometry
                if len(obj.data.vertices) > 0:
                    # Get current average Z of vertices in world space
                    avg_vertex_z = sum((obj.matrix_world @ v.co).z for v in obj.data.vertices) / len(obj.data.vertices)
                    z_offset_needed = layer_z - avg_vertex_z
                    
                    # Move object location by the offset
                    obj.location = (offset_x, offset_y, obj.location.z + z_offset_needed)
                else:
                    # Fallback if no vertices
                    obj.location = (offset_x, offset_y, layer_z)
            else:
                # For substrate or unknown objects, just position XY
                obj.location = (offset_x, offset_y, obj.location.z)
                print(f"Positioning {obj.name} at Z={obj.location.z:.4f} (keeping original Z)")
        
        self.report({'INFO'}, f"Positioned Gerber on STL (scale: {scale_factor:.2f}x)")
        return {'FINISHED'}
    
    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

def menu_func_import(self, context):
    self.layout.operator(ImportGerber.bl_idname, text="Gerber PCB (.gbr)")

def register():
    # Register properties
    bpy.types.Scene.pcb_top_copper_mat = StringProperty(name="Top Copper Material")
    bpy.types.Scene.pcb_bottom_copper_mat = StringProperty(name="Bottom Copper Material")
    bpy.types.Scene.pcb_top_mask_mat = StringProperty(name="Top Mask Material")
    bpy.types.Scene.pcb_bottom_mask_mat = StringProperty(name="Bottom Mask Material")
    bpy.types.Scene.pcb_top_silk_mat = StringProperty(name="Top Silk Material")
    bpy.types.Scene.pcb_bottom_silk_mat = StringProperty(name="Bottom Silk Material")
    bpy.types.Scene.pcb_substrate_mat = StringProperty(name="Substrate Material")
    bpy.types.Scene.pcb_subdivision_level = bpy.props.IntProperty(
        name="Subdivision Level",
        default=1,
        min=0,
        max=3,
        description="Subdivision surface level for smooth geometry"
    )
    
    # Register classes
    bpy.utils.register_class(ImportGerber)
    bpy.utils.register_class(PCB_PT_UtilitiesPanel)
    bpy.utils.register_class(PCB_OT_AssignMaterials)
    bpy.utils.register_class(PCB_OT_MergeLayers)
    bpy.utils.register_class(PCB_OT_SmoothLayers)
    bpy.utils.register_class(PCB_OT_CenterAtOrigin)
    bpy.utils.register_class(PCB_OT_EnhanceQuality)
    bpy.utils.register_class(PCB_OT_OverlayOnSTL)
    
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)

def unregister():
    # Unregister classes
    bpy.utils.unregister_class(ImportGerber)
    bpy.utils.unregister_class(PCB_PT_UtilitiesPanel)
    bpy.utils.unregister_class(PCB_OT_AssignMaterials)
    bpy.utils.unregister_class(PCB_OT_MergeLayers)
    bpy.utils.unregister_class(PCB_OT_SmoothLayers)
    bpy.utils.unregister_class(PCB_OT_CenterAtOrigin)
    bpy.utils.unregister_class(PCB_OT_EnhanceQuality)
    bpy.utils.unregister_class(PCB_OT_OverlayOnSTL)
    
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    
    # Unregister properties
    del bpy.types.Scene.pcb_top_copper_mat
    del bpy.types.Scene.pcb_bottom_copper_mat
    del bpy.types.Scene.pcb_top_mask_mat
    del bpy.types.Scene.pcb_bottom_mask_mat
    del bpy.types.Scene.pcb_top_silk_mat
    del bpy.types.Scene.pcb_bottom_silk_mat
    del bpy.types.Scene.pcb_substrate_mat
    del bpy.types.Scene.pcb_subdivision_level

if __name__ == "__main__":
    register()