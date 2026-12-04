#!/usr/bin/env python3 -i
#
# Copyright 2026 The Khronos Group Inc.
# SPDX-License-Identifier: Apache-2.0

import os
from generator import write
from base_generator import BaseGenerator

# Display name for each graphics pipeline library subset, keyed by the
# <dynamicstate pipelinesubstate=""> value in the XML
PIPELINE_SUB_STATE_NAMES = {
    'Vertex Input': 'Vertex Input',
    'Pre-Rasterization Shader': 'Pre-Rasterization',
    'Fragment Shader': 'Fragment Shader',
    'Fragment Output': 'Fragment Output',
}

# The anchors for the <statecondition special=""> explanations (shaders-special-*)
# are defined in chapters/shaders.adoc, which only builds them when this
# extension is enabled. Without it, name the condition without linking to it.
SPECIAL_ANCHOR_REQUIRES = 'VK_EXT_shader_object'

STATIC_STATE_FLAG_PROTOTYPE = {
    # TODO - Currently not static state here
}

def mergeRequirements(*reqs):
    """Union of definingRequirements dicts (e.g. a name and its aliases), ignoring empty ones.
    If the same extension appears in several with different 'depends', the last one wins."""
    return {ext: depends for r in reqs if r for ext, depends in r.items()}

class DynamicStateOutputGenerator(BaseGenerator):
    """
    DynamicStateOutputGenerator - Generates the AsciiDoc Dynamic State table.
    """

    def __init__(self, errFile=None, warnFile=None, diagFile=None):
        BaseGenerator.__init__(self)
        self.errFile = errFile
        self.warnFile = warnFile
        self.diagFile = diagFile
        # Filled in by prepare() once the registry has been generated
        self.dynamicStateFields = {}
        self.presentCommands = {}
        self.commandAliases = {}
        self.emittedStates = set()

    def writeBlock(self, basename, contents):
        filename = os.path.join(self.genOpts.directory, basename)
        self.logMsg('diag', '# Generating include file:', filename)
        with open(filename, 'w', encoding='utf-8') as fp:
            write(self.genOpts.conventions.warning_comment, file=fp)
            for line in contents:
                write(line, file=fp)

    def getConditionLines(self, reqs):
        """
        Parses definingRequirements dict[extName, depends] into AsciiDoc ifdef/endif lines.
        Handles complex 'depends' scenarios.
        """
        if not reqs:
            return [], []

        # Drop an extension whose requirements (itself plus its depends) include those of another:
        # it can only be enabled when the other is, so it adds nothing to the OR. Without this, an
        # extension which merely lists the command in a conditional <require depends="..."> block
        # makes the condition true in builds where the command itself is not defined.
        needed = {}
        for ext, dep in reqs.items():
            needed[ext] = {ext}
            if dep:
                needed[ext].update(dep.split('+'))

        kept = {}
        for ext, dep in reqs.items():
            redundant = False
            for other in reqs:
                if other != ext and needed[other] <= needed[ext]:
                    redundant = True
            if not redundant:
                kept[ext] = dep
        reqs = kept

        exts = sorted(list(reqs.keys()))
        if exts == ['VK_VERSION_1_0']:
            return [], []

        # Group extensions by their dependency string
        # e.g., {'VK_NV_clip_space_w_scaling': ['VK_EXT_extended_dynamic_state3', 'VK_EXT_shader_object']}
        deps_to_exts = {}
        for ext, dep in reqs.items():
            deps_to_exts.setdefault(dep, []).append(ext)

        # If all defining requirements share the exact same dependencies
        if len(deps_to_exts) == 1:
            dep = list(deps_to_exts.keys())[0]

            open_ifdefs = []
            close_endifs = []

            # The outer OR condition for the extensions providing it
            cond = ",".join(exts)
            open_ifdefs.append(f"ifdef::{cond}[]")
            close_endifs.insert(0, f"endif::{cond}[]")

            # The nested AND condition for the dependencies (e.g., VK_NV_clip_space_w_scaling)
            if dep:
                # '+' in depends represents AND in Vulkan XML
                for sub_dep in dep.split('+'):
                    open_ifdefs.append(f"ifdef::{sub_dep}[]")
                    close_endifs.insert(0, f"endif::{sub_dep}[]")

            return open_ifdefs, close_endifs

        # Fallback for mixed dependencies (e.g., feature promoted to core with no dependencies,
        # but extension retains dependencies). AsciiDoc does not easily support (A AND B) OR C,
        # so we fall back to just tracking the base extensions to prevent hiding core functionality.
        cond = ",".join(exts)
        return [f"ifdef::{cond}[]"], [f"endif::{cond}[]"]

    def prepare(self):
        """Collect what exists in the API being generated, so the table only describes that."""
        # VkDynamicState values by name, including their alias spellings
        self.dynamicStateFields = {}
        if 'VkDynamicState' in self.vk.enums:
            for field in self.vk.enums['VkDynamicState'].fields:
                self.dynamicStateFields[field.name] = field
                self.dynamicStateFields.update({alias: field for alias in field.aliases})

        # Commands aliasing each command (Command.alias only points the other way)
        self.commandAliases = {}
        for cmd in self.vk.commands.values():
            if cmd.alias:
                self.commandAliases.setdefault(cmd.alias, []).append(cmd)

        # Only dynamic state with at least one command in the API being generated is
        # included, so the table does not describe states which do not exist there.
        self.presentCommands = {name: [cmd for cmd in ds.commands if cmd.name in self.vk.commands]
                                for name, ds in self.vk.dynamicStates.items()}
        self.emittedStates = {name for name, cmds in self.presentCommands.items() if cmds}

    def commandRequirements(self, name):
        """definingRequirements of a command together with those of any commands aliasing it."""
        cmd = self.vk.commands.get(name)
        if not cmd:
            return {}
        return mergeRequirements(cmd.definingRequirements,
                                 *(alias.definingRequirements for alias in self.commandAliases.get(name, [])))

    def enumRequirements(self, enumName):
        """definingRequirements of a VkDynamicState value together with those of its aliases."""
        field = self.dynamicStateFields.get(enumName)
        if not field:
            return {}
        return mergeRequirements(field.definingRequirements,
                                 *(self.vk.aliasFieldRequirements.get(alias) for alias in field.aliases))

    def getStateConditions(self, ds):
        """Returns the ifdef/endif lines wrapping a whole dynamic state.
        Uses the VkDynamicState and command of the first command, as that is what defines when the
        state exists. Extensions which only alias them are included, so the state is shown when it
        is available through any of them (this can make the condition broader than the core
        version alone; each command in the row is still wrapped by its own condition)."""
        commands = self.presentCommands[ds.name]
        if not commands:
            return [], []
        reqs = mergeRequirements(self.enumRequirements(commands[0].pipelineEnum),
                                 self.commandRequirements(commands[0].name))
        if not reqs:
            return [], []
        return self.getConditionLines(reqs)

    def shaderStageName(self, ds):
        if ds.shaderStage == 'VK_SHADER_STAGE_ALL':
            return 'Any'
        if not ds.shaderStage:
            return ''
        # VK_SHADER_STAGE_TESSELLATION_EVALUATION_BIT -> Tessellation Evaluation
        raw_stage = ds.shaderStage.replace('VK_SHADER_STAGE_', '').replace('_BIT', '')
        return ' '.join(word.capitalize() for word in raw_stage.split('_'))

    def pipelineStateName(self, ds):
        if not ds.pipelineSubStates:
            # Not graphics (ex VK_DYNAMIC_STATE_RAY_TRACING_PIPELINE_STACK_SIZE_KHR)
            return 'None'
        return ', '.join(PIPELINE_SUB_STATE_NAMES.get(sub_state, sub_state) for sub_state in ds.pipelineSubStates)

    @staticmethod
    def conditionalCell(conditions, linked, plain):
        """Lines for one table cell shown as 'linked' when every ifdef in 'conditions' holds,
        and as 'plain' otherwise.

        'conditions' is a list of single 'ifdef::X[]' lines which must all hold (a conjunction), so
        the complement is the first one which fails: ifdef the ones before it, ifndef it.
        Preprocessor directives must be on their own line to be parsed."""
        if not conditions or linked == plain:
            return [f'| {linked}']

        def endifs(opens):
            return [line.replace('ifdef::', 'endif::', 1).replace('ifndef::', 'endif::', 1) for line in reversed(opens)]

        lines = conditions + [f'| {linked}'] + endifs(conditions)
        for i, condition in enumerate(conditions):
            opens = conditions[:i] + [condition.replace('ifdef::', 'ifndef::', 1)]
            lines += opens + [f'| {plain}'] + endifs(opens)
        return lines

    def dependsOn(self, ds, ds_open):
        """Cell lines for the other dynamic state and/or special condition this state is ignored without.
        Each is only linked where the anchor it links to exists in the build: a state's row only
        exists when its own conditions hold, and the special condition anchors need
        SPECIAL_ANCHOR_REQUIRES. Otherwise it is named without a link. ds_open is the row's own
        conditions, which already hold wherever this cell is shown."""
        linked = []
        plain = []
        conditions = []
        if ds.stateRequired:
            plain.append(f'pname:{ds.stateRequired}')
            if ds.stateRequired in self.emittedStates:
                # Link to that state's own row in this table
                linked.append(f'<<dynamic-state-{ds.stateRequired}, pname:{ds.stateRequired}>>')
                conditions += self.getStateConditions(self.vk.dynamicStates[ds.stateRequired])[0]
            else:
                # That state is not part of this API, so there is no row to link to
                linked.append(f'pname:{ds.stateRequired}')
        if ds.specialRequired:
            plain.append(ds.specialRequired)
            if SPECIAL_ANCHOR_REQUIRES in self.vk.extensions:
                linked.append(f'<<shaders-special-{ds.specialRequired}, {ds.specialRequired}>>')
                conditions.append(f'ifdef::{SPECIAL_ANCHOR_REQUIRES}[]')
            else:
                # Not part of this API, so the anchors can never exist
                linked.append(ds.specialRequired)
        if not linked:
            return ['| None']

        # Repeated conditions, and ones the row already requires, add nothing
        conditions = [c for c in dict.fromkeys(conditions) if c not in ds_open]
        return self.conditionalCell(conditions, ' and '.join(linked), ' and '.join(plain))

    def enabledBy(self, ds):
        """Text for the feature(s) or extension that must be enabled for the state to be available, or None."""
        features = []
        extensions = []
        for enable in ds.enable:
            if enable.feature:
                features.append(f'<<features-{enable.feature}, pname:{enable.feature}>>')
            elif enable.extension:
                extensions.append(f'`apiext:{enable.extension}`')
            # No <dynamicstate> uses version= or property= today

        if features:
            if len(features) == 1:
                return f'Requires the {features[0]} feature'
            return f'Requires any of the {", ".join(features[:-1])} or {features[-1]} features'
        if extensions:
            return f'Requires the {" or ".join(extensions)} extension'
        return None

    def commandLines(self, ds, ds_open):
        """Bullet list of the commands which set this state dynamically, each with its VkDynamicState,
        wrapped in its own ifdef/endif where that differs from the whole row's condition."""
        lines = []
        for cmd in self.presentCommands[ds.name]:
            cmd_str = f'* flink:{cmd.name}'
            if cmd.pipelineEnum and cmd.pipelineEnum in self.dynamicStateFields:
                cmd_str += f' (ename:{cmd.pipelineEnum})'
            if cmd.pipelineOnly:
                cmd_str += ' - pipelines only'

            cmd_reqs = self.commandRequirements(cmd.name)
            cmd_open, cmd_close = self.getConditionLines(cmd_reqs)

            # Only wrap the command if it requires something beyond base 1.0
            # AND it differs from the outer block's conditions
            if cmd_open and cmd_open != ds_open:
                lines.extend(cmd_open)
                lines.append(cmd_str)
                lines.extend(cmd_close)
            else:
                lines.append(cmd_str)
        return lines

    def generate(self):
        out = []

        out.append('.Dynamic State Table')
        out.append('[cols="23%,13%,18%,12%,34%",options="header"]')
        out.append('|====')
        out.append('| Dynamic State | Shader Stage | Pipeline State | Requires Rasterization | Depends On')

        self.prepare()

        for ds_name, ds in self.vk.dynamicStates.items():
            if ds_name not in self.emittedStates:
                continue
            ds_open, ds_close = self.getStateConditions(ds)
            out.extend(ds_open)

            # First row: the name (spanning both rows) and the short attributes
            out.append(f'.2+| [[dynamic-state-{ds_name}]]pname:{ds_name}')
            out.append(f'| {self.shaderStageName(ds)}')
            out.append(f'| {self.pipelineStateName(ds)}')
            out.append(f'| {"Yes" if ds.requiresRasterization else "No"}')
            out.extend(self.dependsOn(ds, ds_open))

            # Second row: everything with a long identifier, spanning the remaining columns.
            # Preprocessor directives must be on their own line to be parsed, so the cell
            # content always starts on the line after the cell separator.
            out.append('4+a|')
            out.extend(self.commandLines(ds, ds_open))

            enabled_by = self.enabledBy(ds)
            if enabled_by:
                out.append(f'* {enabled_by}')

            static_flag = STATIC_STATE_FLAG_PROTOTYPE.get(ds_name)
            if static_flag:
                out.append(f'* Static with code:{static_flag}')

            out.extend(ds_close)

        out.append('|====')

        self.writeBlock(f'dynamic_state_table{self.file_suffix}', out)
